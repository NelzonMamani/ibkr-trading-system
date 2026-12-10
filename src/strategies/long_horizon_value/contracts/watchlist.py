from dataclasses import dataclass
from typing import Optional

@dataclass
class WatchlistEntry:
    symbol: str
    state: str  # NEW, UNDER_REVIEW, VALUED, WAITING_FOR_PRICE, FOCUS
    priority: Optional[int] = None
    notes: Optional[str] = None


def normalize_watchlist_symbol(symbol: object) -> str:
    return symbol.strip().upper() if isinstance(symbol, str) else ""


def watchlist_symbol_value(values: dict, symbol: str | None, *, missing=None, ambiguous=None):
    normalized = normalize_watchlist_symbol(symbol)
    if not normalized:
        return missing
    matches = [
        value for key, value in values.items()
        if key != "default" and normalize_watchlist_symbol(key) == normalized
    ]
    if len(matches) > 1:
        return ambiguous
    return matches[0] if matches else missing
