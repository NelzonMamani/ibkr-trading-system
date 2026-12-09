"""Symbol selection shared by the strategy simulation scaffolds."""

from collections.abc import Iterable


def synthetic_watchlist_symbol(entry: object, *, canonical: bool = True) -> str:
    symbol = entry.get("symbol") if isinstance(entry, dict) else getattr(entry, "symbol", None)
    if not isinstance(symbol, str) or not symbol.strip():
        return ""
    return symbol.strip().upper() if canonical else symbol


def synthetic_watchlist_symbols(watchlist: Iterable[object]) -> list[str]:
    return sorted({symbol for entry in watchlist if (symbol := synthetic_watchlist_symbol(entry))})


def first_synthetic_watchlist_symbol(watchlist: Iterable[object]) -> str:
    """Select in watchlist order while preserving the proxy score's original symbol."""
    for entry in watchlist:
        symbol = synthetic_watchlist_symbol(entry, canonical=False)
        if symbol:
            return symbol
    return ""
