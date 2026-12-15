"""P03 regime facts and offline benchmark structure measurement."""

from collections.abc import Mapping, Sequence
from enum import Enum
from datetime import datetime, time, timedelta, timezone
from hashlib import sha256
import json
from zoneinfo import ZoneInfo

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


# P03_REGIME_SOURCE_V1, governance/07_REGIME_FILTERS.md. Fixture rows
# represent reviewed full New York dates. They never qualify a live source.
_NY = ZoneInfo("America/New_York")
_PUBLISHERS = {
    "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm": (
        30, 90, ("FED_FOMC_RATE_STATEMENT", "FED_FOMC_CHAIR_PRESS_CONFERENCE")),
    "https://www.bls.gov/schedule/": (
        15, 30, ("BLS_EMPLOYMENT_SITUATION", "BLS_CONSUMER_PRICE_INDEX")),
    "https://www.bea.gov/news/schedule": (
        15, 30, ("BEA_GDP_ADVANCE", "BEA_GDP_SECOND", "BEA_GDP_THIRD",
                 "BEA_PERSONAL_INCOME_AND_OUTLAYS")),
}


class ScheduledWindow(str, Enum):
    UNKNOWN = "UNKNOWN"
    INSIDE = "INSIDE"
    OUTSIDE = "OUTSIDE"


def measure_synthetic_schedule(raw: bytes, *, expected_sha256: str,
                               assessed_at: datetime) -> tuple[ScheduledWindow, tuple[str, ...]]:
    """Replay pinned normalized fixture bytes, preserving overlapping event IDs.

    A digest identifies the reviewed fixture, not publisher provenance. An
    empty tuple of releases is represented explicitly as [] for each class.
    No attribution, calendar enrollment, active handoff or trading permission.
    """
    unknown = ScheduledWindow.UNKNOWN, ()
    if (type(raw) is not bytes or sha256(raw).hexdigest() != expected_sha256
            or type(assessed_at) is not datetime or assessed_at.utcoffset() is None):
        return unknown

    def unique(pairs):
        row = dict(pairs)
        if len(row) != len(pairs):
            raise ValueError("duplicate schedule key")
        return row

    def utc(literal):
        instant = datetime.fromisoformat(literal)
        if instant.utcoffset() != timedelta(0):
            raise ValueError("explicit UTC required")
        return instant

    try:
        tape = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        if (type(tape) is not dict or set(tape) != {"schema", "date", "publishers"}
                or tape["schema"] != "P03_SYNTHETIC_SCHEDULE_V1"):
            return unknown
        now = assessed_at.astimezone(timezone.utc)
        day = now.astimezone(_NY).date()
        if tape["date"] != day.isoformat() or type(tape["publishers"]) is not dict:
            return unknown
        midnight = datetime.combine(day, time.min, tzinfo=_NY)
        end = (midnight + timedelta(days=1)).astimezone(timezone.utc)
        if set(tape["publishers"]) != set(_PUBLISHERS):
            return unknown
        matching, seen = [], set()
        for url, (before, after, required) in _PUBLISHERS.items():
            source = tape["publishers"][url]
            if type(source) is not dict or set(source) != {"verified", "valid_through", "classes"}:
                return unknown
            verified, expiry = utc(source["verified"]), utc(source["valid_through"])
            if not verified <= now < expiry <= min(end, verified + timedelta(minutes=15)):
                return unknown
            lead, lag = timedelta(minutes=before), timedelta(minutes=after)
            if now - lag < midnight or now + lead >= end:
                return unknown
            classes = source["classes"]
            if type(classes) is not dict or set(classes) != set(required):
                return unknown
            for name in required:
                if type(classes[name]) is not list:
                    return unknown
                for event in classes[name]:
                    if type(event) is not dict or set(event) != {"id", "local", "zone", "utc"}:
                        return unknown
                    key = event["id"]
                    if (type(key) is not str or not key or key.strip() != key or key in seen
                            or event["zone"] != _NY.key):
                        return unknown
                    seen.add(key)
                    start = utc(event["utc"])
                    # Exact normalized wall-clock literals disallow date-only
                    # inference. A fold disagreement also excludes DST gaps.
                    wall = start.astimezone(_NY).replace(tzinfo=None)
                    local = wall.replace(tzinfo=_NY)
                    if (wall.date() != day or event["local"] != wall.isoformat()
                            or local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset()):
                        return unknown
                    if start - lead <= now <= start + lag:
                        matching.append(key)
        return (ScheduledWindow.INSIDE if matching else ScheduledWindow.OUTSIDE), tuple(matching)
    except (ValueError, TypeError, RecursionError, OverflowError):
        return unknown
