"""Price references observable before the channel entry in offline replay."""
from dataclasses import dataclass
from datetime import timedelta

from src.core.engines.level_engine import LevelEngine
from src.ibkr.market_data_client import HistoricalDataResult
from src.strategies.common.intraday_replay import (
    bound_replay_history, covered_regular_session_window, positive_number,
)
from src.utils.time_utils import to_ny_time

from .boundary import BOUNDARY_METHODS
from .breakout import BREAKOUT_METHODS


@dataclass(frozen=True)
class PriorPeriodLevel:
    period: str  # PREVIOUS_SESSION or PREVIOUS_WEEK
    level: str  # HIGH, LOW, PIVOT, S1, R1, S2 or R2
    history: HistoricalDataResult


@dataclass(frozen=True)
class SessionEmaCross:
    """Cross a predeclared fast or slow session EMA after a boundary test."""

    periods: int = 9


def _prior_closes(window, period):
    cursor = window.previous_close
    if period == "PREVIOUS_SESSION":
        return (cursor,)
    if period != "PREVIOUS_WEEK":
        return ()
    day = to_ny_time(window.current_open).date()
    this_monday = day - timedelta(days=day.weekday())
    last_monday = this_monday - timedelta(days=7)
    closes = []
    while to_ny_time(cursor).date() >= last_monday:
        if to_ny_time(cursor).date() < this_monday:
            closes.append(cursor)
        session = covered_regular_session_window(cursor - timedelta(minutes=1))
        if session is None or session.current_close != cursor or session.previous_close >= cursor:
            return ()
        cursor = session.previous_close
    return tuple(reversed(closes))


def verify_confluence(confluence, replay, bars, bounds, trigger, assessed_at):
    """Bind the reference to this instrument, time, channel side and actual data."""
    if len(bars) < 3 or len(bounds) != len(bars) or replay.side not in ("LONG", "SHORT"):
        return None
    window = covered_regular_session_window(assessed_at)
    if window is None:
        return None
    if isinstance(confluence, SessionEmaCross):
        if replay.method not in BOUNDARY_METHODS or bars[0].timestamp != window.current_open:
            return None
        if any(bar.timestamp != window.current_open + timedelta(minutes=i)
               or not positive_number(bar.volume) for i, bar in enumerate(bars)):
            return None
        if type(confluence.periods) is not int or confluence.periods not in (9, 20) or len(bars) <= confluence.periods:
            return None
        ema = LevelEngine().compute_levels(replay.symbol, bars[:-1], {"session": "RTH"}, {})[f"ema_{confluence.periods}"]
        if not positive_number(ema):
            return None
        old, new = bars[-2].close, bars[-1].close
        if not (old <= ema < new if replay.side == "LONG" else old >= ema > new):
            return None
        return {"confluence": "SESSION_EMA_CROSS", "confluence_trigger_level": ema,
                "confluence_trigger_id": "XL_EMA_RECLAIM", "ema_periods": confluence.periods,
                "ema_last_input_bar_utc": bars[-2].timestamp.isoformat()}

    if not isinstance(confluence, PriorPeriodLevel):
        return None
    if replay.method in BREAKOUT_METHODS:
        upper = replay.side == "LONG"
        # Holds and retests start with a break one bar before confirmation.
        index = -2 if replay.method in ("BREAK_AND_HOLD", "BREAKOUT_RETEST") else -1
    elif replay.method in BOUNDARY_METHODS:
        upper = replay.side == "SHORT"
        index = -BOUNDARY_METHODS[replay.method]
    else:
        return None
    lo, hi = bounds[index]
    rail = hi if upper else lo
    history = confluence.history
    receipt = bound_replay_history(history, row=replay.candidate, assessed_at=bars[0].timestamp)
    if receipt is None or not len(history):
        return None
    request, dispatched, completed = receipt
    if (history.request_id == replay.history.request_id or history.contract_identity != replay.history.contract_identity
            or request.bar_size_setting != "1 day" or request.what_to_show != "TRADES"
            or type(request.use_rth) is not int or request.use_rth != 1
            or type(request.format_date) is not int or request.format_date != 1
            or request.timestamp_semantics != "SIM_SESSION_CLOSE" or request.chart_options_empty is not True
            or any(not positive_number(bar.volume) for bar in history)):
        return None
    closes = _prior_closes(window, confluence.period)
    if tuple(bar.timestamp for bar in history) != closes or dispatched < closes[-1]:
        return None
    high = max(bar.high for bar in history)
    low = min(bar.low for bar in history)
    pivot = (high + low + history[-1].close) / 3
    levels = {"HIGH": high, "LOW": low, "PIVOT": pivot, "R1": 2 * pivot - low,
              "S1": 2 * pivot - high, "R2": pivot + high - low, "S2": pivot - high + low}
    if not isinstance(confluence.level, str):
        return None
    price = levels.get(confluence.level)
    if not positive_number(price) or abs(price - rail) > min(0.001 * rail, 0.1 * (hi - lo)):
        return None
    return {"confluence": confluence.period + "_" + confluence.level, "confluence_level": price,
            "period": "WEEK" if confluence.period == "PREVIOUS_WEEK" else "DAY",
            "confluence_channel_rail": rail, "confluence_first_close_utc": closes[0].isoformat(),
            "confluence_last_close_utc": closes[-1].isoformat(), "confluence_received_utc": completed.isoformat()}
