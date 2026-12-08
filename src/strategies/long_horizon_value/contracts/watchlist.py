from dataclasses import dataclass
from typing import Optional

@dataclass
class WatchlistEntry:
    symbol: str
    state: str  # NEW, UNDER_REVIEW, VALUED, WAITING_FOR_PRICE, FOCUS
    priority: Optional[int] = None
    notes: Optional[str] = None


def watchlist_symbol_value(values: dict, symbol: str | None, *, missing=None, ambiguous=None):
    normalized = str(symbol or "").upper()
    matches = [
        value for key, value in values.items()
        if isinstance(key, str) and key != "default" and key.upper() == normalized
    ]
    if len(matches) > 1:
        return ambiguous
    return matches[0] if matches else missing
