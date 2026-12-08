"""Symbol selection shared by the strategy simulation scaffolds."""

from collections.abc import Iterable


def synthetic_watchlist_symbol(entry: object) -> str:
    symbol = entry.get("symbol") if isinstance(entry, dict) else getattr(entry, "symbol", None)
    return symbol.strip().upper() if isinstance(symbol, str) else ""


def synthetic_watchlist_symbols(watchlist: Iterable[object]) -> list[str]:
    return sorted({symbol for entry in watchlist if (symbol := synthetic_watchlist_symbol(entry))})
