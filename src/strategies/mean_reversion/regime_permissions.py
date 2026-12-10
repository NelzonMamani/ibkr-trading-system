"""P03 regime facts and offline benchmark structure measurement."""

from collections.abc import Mapping, Sequence
from enum import Enum

from .mean_reversion_strategy_policy import MarketRegimeFacts as MarketRegimeFacts
from .mean_reversion_strategy_policy import _finite_number


class BenchmarkOpeningStructure(str, Enum):
    """Directional geometry of one benchmark's completed blocks."""

    UP = "UP"
    DOWN = "DOWN"
    NEITHER = "NEITHER"
    UNKNOWN = "UNKNOWN"


def classify_benchmark_opening_structure(blocks: Sequence[Mapping[str, object]]) -> BenchmarkOpeningStructure:
    """Apply P03_REGIME_SOURCE_V1 geometry to three chronologically ordered blocks.

    The caller supplies the same benchmark's latest three open-aligned,
    completed five-minute blocks. Their identity, ownership, member coverage,
    session and freshness require independent validation. The result carries
    no regime permission or evidence about scheduled events.
    """
    if not isinstance(blocks, Sequence) or len(blocks) != 3:
        return BenchmarkOpeningStructure.UNKNOWN

    ohlc = []
    for block in blocks:
        if not isinstance(block, Mapping):
            return BenchmarkOpeningStructure.UNKNOWN
        prices = tuple(block.get(key) for key in ("open", "high", "low", "close"))
        volume = block.get("volume")
        if not all(_finite_number(price) and price > 0 for price in prices):
            return BenchmarkOpeningStructure.UNKNOWN
        if not _finite_number(volume) or volume < 0:
            return BenchmarkOpeningStructure.UNKNOWN
        open_price, high, low, close = prices
        if not low <= min(open_price, close) <= max(open_price, close) <= high:
            return BenchmarkOpeningStructure.UNKNOWN
        ohlc.append(prices)

    opens, highs, lows, closes = zip(*ohlc, strict=True)
    bodies = tuple(zip(opens, closes, strict=True))
    sequences = (highs, lows, closes)
    if all(close > open_price for open_price, close in bodies) and all(
        first < middle < final for first, middle, final in sequences
    ):
        return BenchmarkOpeningStructure.UP
    if all(close < open_price for open_price, close in bodies) and all(
        first > middle > final for first, middle, final in sequences
    ):
        return BenchmarkOpeningStructure.DOWN
    return BenchmarkOpeningStructure.NEITHER
