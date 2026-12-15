"""Fail-closed HALT_RESUME tape measurements without trading authority.

The input is an immutable, request-owned :class:`HaltResumeEvidenceReceipt`.
The output contains observations only: it deliberately has no trigger, stop,
target, quantity, risk, or order fields.  Strategy activation remains owned by
the canonical Ross policy and setup-family path.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Context, Decimal, localcontext

from src.ibkr.historical_tick_receipt import (
    HaltResumeEvidenceReceipt,
    HistoricalBidAskTick,
    HistoricalLastTick,
)
from src.market_data.candidate_identity import CandidateIdentity
from src.utils.time_utils import to_ny_time


_BUCKET_SECONDS = 10
_BUCKETS_PER_MINUTE = 6
_MEASUREMENT_MINUTES = 2
_BUCKET_COUNT = _BUCKETS_PER_MINUTE * _MEASUREMENT_MINUTES


@dataclass(frozen=True)
class HaltResumeTenSecondBucket:
    """One exact ten-second trade and executable-liquidity observation."""

    start_at_utc: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    trade_count: int
    quote_update_count: int
    widest_spread: Decimal
    minimum_bid_size: Decimal
    minimum_ask_size: Decimal


@dataclass(frozen=True)
class HaltResumeMinuteSummary:
    """Six retained ten-second buckets summarized without a threshold."""

    start_at_utc: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    trade_count: int
    quote_update_count: int
    widest_spread: Decimal
    minimum_bid_size: Decimal
    minimum_ask_size: Decimal
    buckets: tuple[HaltResumeTenSecondBucket, ...]


@dataclass(frozen=True)
class HaltResumeEvidenceMeasurement:
    """Neutral measurements from a complete, paired historical-tick receipt."""

    contract_identity: CandidateIdentity
    client_id: int
    connection_epoch: int
    trades_request_id: int
    bid_ask_request_id: int
    cutoff_at_utc: datetime
    completed_at_utc: datetime
    halted_at_utc: datetime
    resumed_at_utc: datetime
    first_clean_trade_at_utc: datetime
    halt_ordinal: int
    resume_ordinal: int
    first_clean_trade_ordinal: int
    window_start_at_utc: datetime
    window_end_at_utc: datetime
    buckets: tuple[HaltResumeTenSecondBucket, ...]
    minutes: tuple[HaltResumeMinuteSummary, ...]


def _at_utc(epoch: int) -> datetime:
    return datetime.fromtimestamp(epoch, timezone.utc)


def _lossless_price(value: Decimal, field: str) -> None:
    if (type(value) is not Decimal or not value.is_finite() or value <= 0
            or value.adjusted() > 15 or value.as_tuple().exponent < -12):
        raise ValueError(f"unsupported {field} precision")
    if Decimal(str(float(value))) != value:
        # IBKR HistoricalTicksLast/HistoricalTicksBidAsk prices are decoded as
        # binary floats. Do not silently improve or round the callback fact.
        raise ValueError(f"lossy {field}")


def _positive_size(value: Decimal, field: str) -> None:
    if (type(value) is not Decimal or not value.is_finite() or value <= 0
            or value.adjusted() > 15 or value.as_tuple().exponent < -12):
        raise ValueError(f"unsupported {field} precision")


def _trade_episode(
    receipt: HaltResumeEvidenceReceipt,
) -> tuple[int, int, int, tuple[HistoricalLastTick, ...]]:
    rows = receipt.trades.rows
    trading_date = to_ny_time(receipt.end_at_utc).date()
    halt_index = resume_index = None

    for index, row in enumerate(rows):
        if type(row) is not HistoricalLastTick:
            raise ValueError("unexpected historical trade row")
        if to_ny_time(_at_utc(row.time)).date() != trading_date:
            raise ValueError("halt evidence crosses the request trading date")
        if row.unreported or row.special_conditions:
            raise ValueError("unreported or special historical trade")

        marker = row.price == 0 and row.size == 0
        if marker:
            if row.past_limit:
                if halt_index is not None:
                    raise ValueError("ambiguous repeated halt marker")
                halt_index = index
            elif halt_index is None or resume_index is not None or index != halt_index + 1:
                raise ValueError("unpaired unhalt marker")
            else:
                resume_index = index
            continue

        if row.price <= 0 or row.size <= 0 or row.past_limit:
            raise ValueError("unclean historical trade")
        _lossless_price(row.price, "historical trade price")
        _positive_size(row.size, "historical trade size")
        if halt_index is not None and resume_index is None:
            raise ValueError("trade interrupts halt marker pair")

    if halt_index is None or resume_index is None or resume_index != halt_index + 1:
        raise ValueError("missing adjacent halt/unhalt marker pair")

    first_trade_index = next(
        (index for index in range(resume_index + 1, len(rows))
         if rows[index].price > 0 and rows[index].size > 0),
        None,
    )
    if first_trade_index is None:
        raise ValueError("missing clean trade after unhalt marker")
    return halt_index, resume_index, first_trade_index, rows


def _window_start(resumed_epoch: int) -> int:
    return resumed_epoch + (-resumed_epoch) % 60


def _trade_buckets(
    rows: tuple[HistoricalLastTick, ...],
    *,
    resume_index: int,
    start: int,
    end: int,
) -> tuple[tuple[HistoricalLastTick, ...], ...]:
    buckets: list[list[HistoricalLastTick]] = [[] for _ in range(_BUCKET_COUNT)]
    witnessed_end = False
    for row in rows[resume_index + 1:]:
        if row.time >= end:
            witnessed_end = True
        if start <= row.time < end:
            buckets[(row.time - start) // _BUCKET_SECONDS].append(row)
    if not witnessed_end:
        raise ValueError("trade tape does not witness the complete window")
    if not all(buckets):
        raise ValueError("missing completed ten-second trade bucket")
    return tuple(tuple(bucket) for bucket in buckets)


def _quote_buckets(
    receipt: HaltResumeEvidenceReceipt,
    *,
    resumed_epoch: int,
    start: int,
    end: int,
) -> tuple[tuple[HistoricalBidAskTick, ...], ...]:
    buckets: list[list[HistoricalBidAskTick]] = [[] for _ in range(_BUCKET_COUNT)]
    witnessed_end = False
    rows = receipt.bid_ask.rows
    for row in rows:
        if type(row) is not HistoricalBidAskTick:
            raise ValueError("unexpected historical BID_ASK row")

    # A full response may have stopped at IBKR's requested-tick limit. In
    # that case an earliest row at (or after) the measurement boundary does
    # not prove that the first bucket is complete: earlier same-second or
    # later-in-bucket updates may have been truncated. A row strictly before
    # the boundary, or a response shorter than the requested limit, proves the
    # left edge without inventing missing liquidity facts.
    if (receipt.bid_ask.received_count >= receipt.bid_ask.number_of_ticks
            and (not rows or min(row.time for row in rows) >= start)):
        raise ValueError("quote tape does not witness the window left boundary")

    for row in rows:
        # TRADES and BID_ASK are separate requests with second-resolution
        # timestamps, so a quote stamped in the unhalt second has no provable
        # cross-family ordering. Only a strictly later quote can be treated as
        # post-resume liquidity evidence.
        if row.time <= resumed_epoch:
            continue
        _lossless_price(row.bid, "historical bid price")
        _lossless_price(row.ask, "historical ask price")
        _positive_size(row.bid_size, "historical bid size")
        _positive_size(row.ask_size, "historical ask size")
        if row.ask <= row.bid or row.bid_past_low or row.ask_past_high:
            raise ValueError("non-executable historical quote")
        if row.time >= end:
            witnessed_end = True
        if start <= row.time < end:
            buckets[(row.time - start) // _BUCKET_SECONDS].append(row)
    if not witnessed_end:
        raise ValueError("quote tape does not witness the complete window")
    if not all(buckets):
        raise ValueError("missing completed ten-second quote bucket")
    return tuple(tuple(bucket) for bucket in buckets)


def _make_bucket(
    start: int,
    index: int,
    trades: tuple[HistoricalLastTick, ...],
    quotes: tuple[HistoricalBidAskTick, ...],
) -> HaltResumeTenSecondBucket:
    prices = tuple(row.price for row in trades)
    # Accepted callback values contain at most 16 integer digits and 12
    # fractional digits. Isolate exact arithmetic from ambient Decimal policy.
    with localcontext(Context(prec=50)):
        spreads = tuple(row.ask - row.bid for row in quotes)
        volume = sum((row.size for row in trades), Decimal(0))
    return HaltResumeTenSecondBucket(
        start_at_utc=_at_utc(start + index * _BUCKET_SECONDS),
        open=prices[0],
        high=max(prices),
        low=min(prices),
        close=prices[-1],
        volume=volume,
        trade_count=len(trades),
        quote_update_count=len(quotes),
        widest_spread=max(spreads),
        minimum_bid_size=min(row.bid_size for row in quotes),
        minimum_ask_size=min(row.ask_size for row in quotes),
    )


def _make_minute(
    buckets: tuple[HaltResumeTenSecondBucket, ...],
) -> HaltResumeMinuteSummary:
    with localcontext(Context(prec=50)):
        volume = sum((bucket.volume for bucket in buckets), Decimal(0))
    return HaltResumeMinuteSummary(
        start_at_utc=buckets[0].start_at_utc,
        open=buckets[0].open,
        high=max(bucket.high for bucket in buckets),
        low=min(bucket.low for bucket in buckets),
        close=buckets[-1].close,
        volume=volume,
        trade_count=sum(bucket.trade_count for bucket in buckets),
        quote_update_count=sum(bucket.quote_update_count for bucket in buckets),
        widest_spread=max(bucket.widest_spread for bucket in buckets),
        minimum_bid_size=min(bucket.minimum_bid_size for bucket in buckets),
        minimum_ask_size=min(bucket.minimum_ask_size for bucket in buckets),
        buckets=buckets,
    )


def measure_halt_resume_evidence(
    receipt: HaltResumeEvidenceReceipt,
) -> HaltResumeEvidenceMeasurement:
    """Measure two complete post-resume minutes; never grant entry authority."""

    if type(receipt) is not HaltResumeEvidenceReceipt:
        raise ValueError("typed halt/resume evidence receipt is required")
    halt_index, resume_index, first_trade_index, rows = _trade_episode(receipt)
    resumed_epoch = rows[resume_index].time
    start = _window_start(resumed_epoch)
    end = start + _MEASUREMENT_MINUTES * 60
    if end > int(receipt.end_at_utc.timestamp()):
        raise ValueError("receipt cutoff precedes the complete measurement window")

    trades = _trade_buckets(
        rows, resume_index=resume_index, start=start, end=end,
    )
    quotes = _quote_buckets(
        receipt, resumed_epoch=resumed_epoch, start=start, end=end,
    )
    buckets = tuple(
        _make_bucket(start, index, trade_rows, quote_rows)
        for index, (trade_rows, quote_rows) in enumerate(zip(trades, quotes))
    )
    minutes = tuple(
        _make_minute(buckets[index:index + _BUCKETS_PER_MINUTE])
        for index in range(0, _BUCKET_COUNT, _BUCKETS_PER_MINUTE)
    )
    return HaltResumeEvidenceMeasurement(
        contract_identity=receipt.contract_identity,
        client_id=receipt.trades.client_id,
        connection_epoch=receipt.trades.connection_epoch,
        trades_request_id=receipt.trades.request_id,
        bid_ask_request_id=receipt.bid_ask.request_id,
        cutoff_at_utc=receipt.end_at_utc,
        completed_at_utc=receipt.completed_at_utc,
        halted_at_utc=_at_utc(rows[halt_index].time),
        resumed_at_utc=_at_utc(resumed_epoch),
        first_clean_trade_at_utc=_at_utc(rows[first_trade_index].time),
        halt_ordinal=rows[halt_index].ordinal,
        resume_ordinal=rows[resume_index].ordinal,
        first_clean_trade_ordinal=rows[first_trade_index].ordinal,
        window_start_at_utc=_at_utc(start),
        window_end_at_utc=_at_utc(end),
        buckets=buckets,
        minutes=minutes,
    )
