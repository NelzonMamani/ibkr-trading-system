"""Symbol selection shared by the research strategy scaffolds."""

from collections.abc import Iterable


def synthetic_watchlist_symbols(watchlist: Iterable[object]) -> list[str]:
    symbols: set[str] = set()
    for entry in watchlist:
        symbol = entry.get("symbol") if isinstance(entry, dict) else getattr(entry, "symbol", None)
        if isinstance(symbol, str) and symbol.strip():
            symbols.add(symbol.strip().upper())
    return sorted(symbols)
