"""Completed intraday charts for observational watchlist replay only."""
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from math import fsum, isfinite

from src.market_data.session_pct_change import resolve_market_session_label
from src.strategies.common.candles.candle_types import Candle
from .pattern_inputs import IndicatorSet, LevelSet, LiquidityContext, PatternInputs, _session_context_for
from .pattern_inputs import _ema


def _positive(value):
    return type(value) in (float, int) and 0 < value < 2**63 and isfinite(value)


def _session_vwap(row, completed, session, count):
    from src.scanner.ross_watch_history import WatchMinute

    if (not count or len(completed) < count or type(row.get("con_id")) is not int
            or row["con_id"] <= 0):
        return None, {}
    window = completed[-count:]
    if any(type(bar) is not WatchMinute or bar.symbol != row["symbol"] or type(bar.con_id) is not int or bar.con_id != row["con_id"]
           or not _positive(bar.wap) or not bar.low <= bar.wap <= bar.high for bar in window):
        return None, {}
    # All bars are contiguous by construction. A rolling chart cannot replace the session.
    value = fsum(bar.wap * bar.volume for bar in window) / fsum(bar.volume for bar in window)
    return value, {"vwap": f"IBKR_TRADES_1M_WAP_{session}"}


def build_watch_chart(row, bars, *, as_of) -> PatternInputs | None:
    """Consume contract-bound, oldest-first normalized 1m bars. No data requests."""
    if not isinstance(row, Mapping) or not isinstance(bars, (list, tuple)):
        return None
    symbol = row.get("symbol")
    if not isinstance(symbol, str) or not symbol.strip():
        return None
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        return None
    clock = as_of.astimezone(timezone.utc)
    end = clock.replace(second=0, microsecond=0)
    completed = []
    previous = None
    for bar in bars:
        if not isinstance(bar, Candle) or not isinstance(bar.timestamp, datetime) or bar.timestamp.utcoffset() is None:
            return None
        stamp = bar.timestamp.astimezone(timezone.utc)
        if stamp > end or stamp.second or stamp.microsecond or (previous and stamp <= previous):
            return None
        if previous and stamp - previous != timedelta(minutes=1):
            completed.clear()  # only the uninterrupted suffix may seed the EMAs
        previous = stamp
        if stamp == end:
            continue
        if (not all(_positive(v) for v in (bar.open, bar.high, bar.low, bar.close, bar.volume))
                or not bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high):
            return None
        completed.append(bar)
    if len(completed) < 20 or completed[-1].timestamp != end - timedelta(minutes=1):
        return None
    from src.scanner.ross_watch_history import session_window
    coarse, count = session_window(end)
    session = row.get("session") or resolve_market_session_label(clock)
    # The generic pattern helper defaults unknown labels to PRE. Never use
    # that fallback to authenticate a session or accept a stale session row.
    if (not coarse or not isinstance(session, str)
            or (coarse == "PRE" and session.upper().strip() not in ("PRE", "PREMARKET"))
            or _session_context_for(session) != _session_context_for(coarse)):
        return None
    vwap, provenance = _session_vwap(row, completed, coarse, count)
    completed = completed[-50:]
    closes = [bar.close for bar in completed]
    bid, ask = row.get("bid"), row.get("ask")
    spread = ask - bid if _positive(bid) and _positive(ask) and ask >= bid else None
    flags = row.get("data_quality_flags") or []
    if not isinstance(flags, (list, tuple, set)):
        return None
    return PatternInputs(
        symbol=symbol, timeframe="1m", session_context=_session_context_for(session),
        candles=completed, timeframe_candles={"1m": completed}, observed_at_utc=clock,
        session_label=session, data_quality_flags=list(flags),
        levels=LevelSet(
            resistance_levels=tuple(sorted({bar.high for bar in completed[:-1]})),
            support_levels=tuple(sorted({bar.low for bar in completed[:-1]})),
        ),
        indicators=IndicatorSet(ema9=_ema(closes, 9), ema20=_ema(closes, 20),
                                ema50=_ema(closes, 50) if len(closes) >= 50 else None,
                                vwap=vwap),
        indicator_provenance=provenance,
        liquidity_context=LiquidityContext(spread=spread),
        timeframe_provenance={"1m": "READ_ONLY_WATCH_COMPLETED"},
    )
