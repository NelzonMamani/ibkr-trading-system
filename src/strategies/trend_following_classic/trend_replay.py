"""Offline long trend trades. Only a supplied, fresh executable quote can fill shares."""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from math import floor, isfinite
from statistics import fmean

from src.models.data_models import TradeIntent
from src.strategies.common.intraday_replay import (
    aware_time, bound_adjusted_replay_daily_history, covered_regular_session_window,
    covered_replay_close_sessions, positive_number,
)
from src.strategies.trend_following_classic.trend_signals import trend_transition
from src.strategies.common.replay_fill_quote import displayed_shares, fresh_replay_quote


@dataclass(frozen=True)
class TrendPosition:
    symbol: str
    con_id: int
    entered_at: datetime
    last_quote_at: datetime
    starting_cash: float
    cash: float
    max_risk: float
    fee_per_share: float
    atr: float
    stop: float
    unit_shares: int
    max_units: int
    units_entered: int
    last_add_price: float
    shares: int
    average_entry: float
    net_realized: float
    method: str | None = None
    exit_reason: str | None = None
    last_assessed_at: datetime | None = None


def open_trend(intent, quote, *, cash, max_risk, fee_per_share, as_of, atr=None, max_units=1):
    """Reserve entry/exit fees and allocate at most one unit for this observation."""
    if (not isinstance(intent, TradeIntent) or intent.synthetic is not True
            or intent.strategy_name != 'TrendFollowingClassicStrategy' or intent.direction != 'LONG'
            or not isinstance(intent.setup_metadata, dict) or type(max_units) is not int
            or not 1 <= max_units <= 4 or not positive_number(max_risk) or not positive_number(cash)
            or type(fee_per_share) not in (int, float) or not isfinite(fee_per_share) or fee_per_share < 0):
        return None
    data = intent.setup_metadata
    atr = data.get('atr') if atr is None else atr
    decided = aware_time(data.get('decision_at'))
    if (not fresh_replay_quote(quote, as_of, intent.symbol, data.get('con_id'))
            or decided is None or not decided <= aware_time(quote.market_timestamp_utc) <= decided + timedelta(seconds=5)
            or not positive_number(atr) or not positive_number(intent.stop_loss_price)
            or intent.stop_loss_price >= quote.bid):
        return None
    # Allocate the campaign's initial risk equally across the permitted units.
    distance = max(atr, quote.ask - intent.stop_loss_price) + 2 * fee_per_share
    quantity = min(floor(max_risk / max_units / distance), displayed_shares(quote.ask_size),
                   floor(cash / (quote.ask + 2 * fee_per_share)))
    if quantity <= 0:
        return None
    spent = quantity * (quote.ask + fee_per_share)
    return TrendPosition(quote.symbol, quote.con_id, aware_time(quote.market_timestamp_utc), aware_time(quote.market_timestamp_utc),
                         cash, cash-spent, max_risk, fee_per_share, atr, intent.stop_loss_price,
                         quantity, max_units, 1, quote.ask, quantity, quote.ask, -quantity*fee_per_share, data.get("method"), last_assessed_at=as_of)


def manage_trend(position, quote, *, as_of, trail_stop=None, trend_exit=False, add=False, signal_at=None):
    """Signal-based changes require evidence available by the execution quote.

    Stops operate from existing state. A newer evidenced trailing level can only
    tighten the stop. Signal loss and stop liquidation take precedence over adds.
    """
    if not isinstance(position, TrendPosition) or type(add) is not bool or type(trend_exit) is not bool:
        raise ValueError('invalid trend position or decision')
    if not position.shares or not fresh_replay_quote(quote, as_of, position.symbol, position.con_id):
        return position
    stamp = aware_time(quote.market_timestamp_utc)
    if stamp <= position.last_quote_at or (position.last_assessed_at and as_of < position.last_assessed_at):
        return position
    signal_at = aware_time(signal_at)
    actionable = signal_at is not None and position.entered_at <= signal_at <= stamp
    stop = position.stop
    if actionable and positive_number(trail_stop):
        stop = max(stop, trail_stop)
    updated = replace(position, last_quote_at=stamp, last_assessed_at=as_of, stop=stop)
    reason = position.exit_reason
    if reason is None:
        if quote.bid <= stop:
            reason = 'STOP'
        elif actionable and trend_exit:
            reason = 'TREND_EXIT'
    fee = position.fee_per_share
    if reason is not None:
        qty = min(position.shares, displayed_shares(quote.bid_size))
        return replace(updated, shares=position.shares-qty, exit_reason=reason,
                       cash=position.cash + qty*(quote.bid-fee),
                       net_realized=position.net_realized + qty*(quote.bid-position.average_entry-fee))
    if (not add or not actionable or position.units_entered >= position.max_units
            or quote.bid < position.last_add_price + .5 * position.atr):
        return updated
    # Cash after liquidating original units at the stop (including closing fees).
    # Existing gains never increase the original campaign risk allowance.
    stop_equity = position.cash + position.shares*(stop-fee)
    risk_left = position.max_risk - max(0., position.starting_cash-stop_equity)
    qty = min(position.unit_shares, displayed_shares(quote.ask_size),
              floor(max(0., risk_left) / (quote.ask-stop+2*fee)),
              floor(max(0., position.cash-position.shares*fee) / (quote.ask+2*fee)))
    if qty <= 0:
        return updated
    total = position.shares + qty
    return replace(updated, units_entered=position.units_entered+1, shares=total,
                   average_entry=(position.average_entry*position.shares + quote.ask*qty)/total,
                   last_add_price=quote.ask, cash=position.cash-qty*(quote.ask+fee),
                   net_realized=position.net_realized-qty*fee)

def manage_daily_trend(position, quote, daily_history, *, as_of, add=False):
    """Update using the newest completed exchange session, then simulate at a fresh RTH bid.

    System 1 (including the failsafe entry) trails the ten-session low; System 2
    trails the twenty-session low. Other rules trail a 20-session high less three
    20-session ATRs, using the arithmetic mean of true ranges. Moving-average
    and other signed close rules also exit on an observed bearish transition.
    """
    if not isinstance(position, TrendPosition):
        raise ValueError("invalid trend position")
    if not fresh_replay_quote(quote, as_of, position.symbol, position.con_id):
        return position
    stamp = aware_time(quote.market_timestamp_utc)
    if not position.shares or stamp <= position.last_quote_at:
        return position
    # Invalid new history cannot revoke the protective stop or a pending liquidation.
    session = covered_regular_session_window(stamp)
    receipt = bound_adjusted_replay_daily_history(daily_history, row=position, assessed_at=stamp)
    if (session is None or receipt is None or len(daily_history) < 21
            or daily_history[-1].timestamp != session.previous_close
            or daily_history[-1].timestamp < position.entered_at
            or receipt[0] < session.previous_close
            or not covered_replay_close_sessions(tuple(b.timestamp for b in daily_history))):
        return manage_trend(position, quote, as_of=as_of)
    bars = daily_history.bars
    if position.method in {"TURTLE_S1_20", "TURTLE_S1_FAILSAFE_55", "TURTLE_S2_55"}:
        days = 20 if position.method == "TURTLE_S2_55" else 10
        trail = min(b.low for b in bars[-days:])
        # An intraday penetration in a **completed** bar is known only after its
        # report arrives. A quote-based simulator can subsequently sell at bid.
        previous_channel = min(b.low for b in bars[-days-1:-1])
        observed_price = bars[-1].low
        last_session = covered_regular_session_window(bars[-1].timestamp - timedelta(minutes=1))
        if position.entered_at > last_session.current_open:
            # The daily low could precede our fill. The closing price is ordered.
            observed_price = bars[-1].close
        reverse = observed_price < previous_channel
    else:
        atr = fmean(max(b.high-b.low, abs(b.high-p.close), abs(b.low-p.close))
                    for p, b in zip(bars[-21:-1], bars[-20:]))
        trail = max(b.high for b in bars[-20:]) - 3*atr
        reverse = trend_transition(position.method, [b.close for b in bars]) == -1
    return manage_trend(position, quote, as_of=as_of, trail_stop=trail,
                        signal_at=receipt[1], trend_exit=reverse, add=add)
