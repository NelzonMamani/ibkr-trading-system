"""Closing-auction imbalance hypotheses for pre-close continuous-market replay."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from statistics import median

from src.strategies.common.intraday_replay import aware_time, covered_regular_session_window


METHODS = {name: ("SF_POWER_HOUR_EXPANSION", "XL_RANGE_BREAK") for name in (
    "CLOSING_IMBALANCE_PERSISTENCE", "CLOSING_IMBALANCE_BUILD", "CLOSING_IMBALANCE_FLIP")}

_FEEDS = {"NASDAQ": "NASDAQ_NOII", "NYSE": "NYSE_PILLAR_IMBALANCES"}


@dataclass(frozen=True)
class AuctionObservation:
    sequence: int
    published: datetime
    received: datetime
    buy_or_sell: str
    imbalance_shares: int
    paired_shares: int
    reference_price: float


@dataclass(frozen=True)
class ClosingAuctionEvidence:
    symbol: str
    con_id: int
    listing: str
    feed: str
    auction_kind: str
    auction_close: datetime
    earlier: AuctionObservation
    latest: AuctionObservation


def _valid_observation(row, start, end):
    return (isinstance(row, AuctionObservation)
            and all(type(v) is int and v > 0 for v in (row.sequence, row.imbalance_shares, row.paired_shares))
            and row.buy_or_sell in ("BUY", "SELL")
            and type(row.reference_price) in (float, int) and isfinite(row.reference_price)
            and row.reference_price > 0 and aware_time(row.published) is not None
            and aware_time(row.received) is not None and start <= row.published <= row.received <= end)


def detect(method, side, bars, replay, assessed_at):
    receipt = replay.auction
    if (method not in METHODS or side not in ("LONG", "SHORT") or not isinstance(receipt, ClosingAuctionEvidence)
            or not isinstance(receipt.listing, str) or receipt.listing not in _FEEDS
            or receipt.feed != _FEEDS[receipt.listing] or receipt.auction_kind != "CLOSING"
            or receipt.symbol != replay.symbol or type(receipt.con_id) is not int
            or receipt.con_id != replay.candidate.con_id or not replay.history.contract_identity
            or replay.history.contract_identity.primary_exchange != receipt.listing):
        return None
    window = covered_regular_session_window(assessed_at)
    if window is None or receipt.auction_close != window.current_close:
        return None
    count = replay.baseline_bars
    if type(count) is not int or count < 3 or len(bars) < count+1:
        return None
    formation, current = bars[-count-1:-1], bars[-1]
    end = current.timestamp + timedelta(minutes=1)
    if not end <= assessed_at < window.current_close - timedelta(minutes=1):
        return None
    opening = window.current_close - timedelta(minutes=10)
    a, b = receipt.earlier, receipt.latest
    if not all(_valid_observation(r, opening, end) for r in (a, b)):
        return None
    if not (a.sequence < b.sequence and a.received <= b.published
            and timedelta(seconds=5) <= b.published-a.published <= timedelta(seconds=60)
            and end - b.published <= timedelta(seconds=15)):
        return None
    wanted = "BUY" if side == "LONG" else "SELL"
    if b.buy_or_sell != wanted or b.imbalance_shares < .10*b.paired_shares:
        return None
    ratio = (b.imbalance_shares / b.paired_shares) / (a.imbalance_shares / a.paired_shares)
    if method == "CLOSING_IMBALANCE_FLIP":
        qualifies = a.buy_or_sell != wanted and a.imbalance_shares >= .10*a.paired_shares
    elif method == "CLOSING_IMBALANCE_BUILD":
        qualifies = (a.buy_or_sell == wanted and b.imbalance_shares >= 1.5*a.imbalance_shares and ratio >= 1.5)
    else:
        qualifies = (a.buy_or_sell == wanted and a.imbalance_shares >= .10*a.paired_shares and .8 <= ratio < 1.5)
    if not qualifies or current.volume <= median(x.volume for x in formation):
        return None
    long = side == "LONG"
    direction = 1 if long else -1
    trigger = max(bar.high for bar in formation) if long else min(bar.low for bar in formation)
    if (direction*(b.reference_price-a.reference_price) < 0
            or direction*(current.close-trigger) <= 0 or direction*(current.close-current.open) <= 0):
        return None
    stop = current.low if long else current.high
    width = max(bar.high for bar in formation) - min(bar.low for bar in formation)
    target = trigger + direction * width
    extreme = current.high if long else current.low
    if direction*(target-extreme) <= 0:
        return None
    return trigger, stop, target
