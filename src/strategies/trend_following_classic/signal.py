"""Combine a completed daily trend with a separately measured opening trigger in SIM."""
from statistics import fmean

from src.models.data_models import TradeIntent
from src.strategies.common.intraday_replay import (
    bound_adjusted_replay_daily_history, covered_replay_close_sessions, positive_number,
)
from src.strategies.trend_following_classic import (
    breakout_signals, excess_monthly, structure, trend_directional, trend_signals,
)


def classic_entry(replay, quote, now, window, previous, current, trigger_end):
    daily = replay.daily_history
    receipt = bound_adjusted_replay_daily_history(daily, row=replay.candidate, assessed_at=window.current_open)
    if (receipt is None or len(daily) < 21 or receipt[0] < window.previous_close
            or daily.request_id == replay.history.request_id
            or daily.contract_identity != replay.history.contract_identity
            or daily[-1].timestamp != window.previous_close
            or not isinstance(replay.method, str)
            or replay.setup_family not in ("SF_RANGE_EXPANSION", "SF_KEY_LEVEL_RECLAIM")
            or not positive_number(quote.ask_size) or not positive_number(quote.bid_size)):
        return None
    bars = daily.bars
    detector = next((module for module in (trend_signals, trend_directional, structure, breakout_signals)
                     if replay.method in module.METHODS), None)
    if replay.method == "CASH_EXCESS_12M":
        if (window.previous_session[:7] == window.target_session[:7]
                or not excess_monthly.detect_excess_12m(replay.monthly_returns,
                    con_id=replay.candidate.con_id, as_of=window.current_open)):
            return None
    elif detector is None or not detector.detect(replay.method, bars):
        return None
    if not covered_replay_close_sessions(tuple(bar.timestamp for bar in bars)):
        return None
    if replay.setup_family == "SF_RANGE_EXPANSION":
        level = previous.high
        # A local opening break below the preceding signal day's low has
        # already lost that daily structure, even when minute volume expands.
        if not (current.range > previous.range and min(current.close, quote.bid) > max(level, bars[-1].low)):
            return None
        trigger = "XL_RANGE_BREAK"
        invalidation = "INV_RANGE_FAILURE"
    else:
        level = bars[-1].close
        if not (previous.close <= level < min(current.close, quote.bid)):
            return None
        trigger = "XL_MEASURED_MOVE"
        invalidation = "INV_LEVEL_LOSS"
    atr = fmean(max(bar.high-bar.low, abs(bar.high-prev.close), abs(bar.low-prev.close))
                for prev, bar in zip(bars[-21:-1], bars[-20:]))
    stop = quote.ask - 2*atr
    if detector is breakout_signals:
        breakout = breakout_signals.breakout_signal(replay.method, bars)
        stop = breakout.stop_level
        if quote.bid <= breakout.trigger_level:
            return None
    if not (positive_number(atr) and positive_number(stop) and stop < quote.bid):
        return None
    row = replay.candidate
    intent = TradeIntent(
        symbol=row.symbol, direction="LONG", strategy_name="TrendFollowingClassicStrategy",
        trader_type="MOMENTUM", synthetic=True, confidence=0.0, rvol=row.rvol,
        rationale=f"{replay.method} confirmed on adjusted daily history and opening {replay.setup_family}.",
        pattern_name=replay.method, setup_family_id=replay.setup_family, trigger_id=trigger,
        stop_loss_price=stop, invalidation_level=level, decision_id=f"P18:{row.con_id}:{trigger_end.isoformat()}:{replay.method}",
        setup_metadata={"con_id": row.con_id, "method": replay.method, "decision_at": now.isoformat(),
                        "daily_end": bars[-1].timestamp.isoformat(), "daily_request_id": daily.request_id,
                        "atr": atr, "trigger_level": level, "invalidation": invalidation,
                        "entry_ask": quote.ask, "entry_price_basis": "EXECUTABLE_QUOTE"},
    )
    intent.entry_price = quote.ask
    return intent
