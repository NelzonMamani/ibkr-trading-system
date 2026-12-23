"""Offline typed watch bars only. No second subscription owner."""
from dataclasses import dataclass
from datetime import datetime
from src.market_data.session_pct_change import resolve_market_session_context, _session_elapsed_and_full_seconds
from src.strategies.common.candles.candle_types import Candle


@dataclass(frozen=True)
class WatchMinute(Candle):
    symbol: str = ""
    con_id: int = 0
    wap: float | None = None


@dataclass(frozen=True)
class WatchTenSeconds(Candle):
    symbol: str = ""
    con_id: int = 0


def session_window(end):
    if not isinstance(end, datetime) or end.utcoffset() is None:
        return None, 0
    session = resolve_market_session_context(end).coarse
    if session not in ("PRE", "RTH", "AH"):
        return None, 0
    elapsed, _ = _session_elapsed_and_full_seconds(session, end)
    return session, elapsed // 60
