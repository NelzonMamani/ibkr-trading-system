"""Immutable, non-authoritative historical tick acquisition receipts.

These types bind callback facts for a future owned IBKR historical-tick
request.  They do not initiate a request and do not grant strategy authority.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from src.market_data.candidate_identity import CandidateIdentity


_TERMINAL_STATUSES = frozenset(
    {"COMPLETE", "TIMEOUT", "ERROR", "DISCONNECTED", "CANCELLED"}
)


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _decimal(value: Decimal, field: str, *, positive: bool = False) -> None:
    if type(value) is not Decimal or not value.is_finite():
        raise ValueError(f"invalid {field}")
    if (positive and value <= 0) or (not positive and value < 0):
        raise ValueError(f"invalid {field}")


@dataclass(frozen=True)
class HistoricalLastTick:
    """One HistoricalTicksLast callback row with original callback ordinal."""

    con_id: int
    request_id: int
    ordinal: int
    time: int
    price: Decimal
    size: Decimal
    past_limit: bool
    unreported: bool
    exchange: str
    special_conditions: str

    def __post_init__(self) -> None:
        if (type(self.con_id) is not int or self.con_id <= 0
                or type(self.request_id) is not int or self.request_id < 0
                or type(self.ordinal) is not int or self.ordinal < 0
                or type(self.time) is not int or self.time <= 0
                or type(self.past_limit) is not bool
                or type(self.unreported) is not bool
                or type(self.exchange) is not str
                or type(self.special_conditions) is not str):
            raise ValueError("invalid historical last tick identity")
        _decimal(self.price, "trade price")
        _decimal(self.size, "trade size")


@dataclass(frozen=True)
class HistoricalBidAskTick:
    """One HistoricalTicksBidAsk callback row, including size-only updates."""

    con_id: int
    request_id: int
    ordinal: int
    time: int
    bid: Decimal
    ask: Decimal
    bid_size: Decimal
    ask_size: Decimal
    bid_past_low: bool
    ask_past_high: bool

    def __post_init__(self) -> None:
        if (type(self.con_id) is not int or self.con_id <= 0
                or type(self.request_id) is not int or self.request_id < 0
                or type(self.ordinal) is not int or self.ordinal < 0
                or type(self.time) is not int or self.time <= 0
                or type(self.bid_past_low) is not bool
                or type(self.ask_past_high) is not bool):
            raise ValueError("invalid historical bid/ask tick identity")
        # Preserve raw callback facts here, including removed sides, zero size,
        # and locked/crossed markets. Executable-liquidity policy belongs to a
        # later strategy evidence validator, not this diagnostic transport.
        for field in ("bid", "ask", "bid_size", "ask_size"):
            _decimal(getattr(self, field), field)


@dataclass(frozen=True)
class HistoricalTickReceipt:
    """One terminal, request-owned historical tick callback receipt.

    Rows remain diagnostic on failed requests, but only a COMPLETE receipt can
    participate in :class:`HaltResumeEvidenceReceipt`.
    """

    status: str
    contract_identity: CandidateIdentity
    client_id: int
    connection_epoch: int
    request_id: int
    number_of_ticks: int
    what_to_show: str
    use_rth: bool
    ignore_size: bool
    end_at_utc: datetime
    completed_at_utc: datetime
    done: bool
    received_count: int
    rows: tuple[HistoricalLastTick | HistoricalBidAskTick, ...] = ()
    timeout_source: str | None = None
    error_code: int | None = None

    def __post_init__(self) -> None:
        end_at = _utc(self.end_at_utc, "end_at_utc")
        completed = _utc(self.completed_at_utc, "completed_at_utc")
        object.__setattr__(self, "end_at_utc", end_at)
        object.__setattr__(self, "completed_at_utc", completed)
        if type(self.rows) is not tuple:
            raise ValueError("historical tick rows must be a tuple")
        identity = self.contract_identity
        if (type(self.status) is not str or self.status not in _TERMINAL_STATUSES
                or type(identity) is not CandidateIdentity
                or type(identity.con_id) is not int or identity.con_id <= 0
                or type(self.client_id) is not int or self.client_id < 0
                or type(self.connection_epoch) is not int or self.connection_epoch < 0
                or type(self.request_id) is not int or self.request_id < 0
                or type(self.number_of_ticks) is not int
                or not 1 <= self.number_of_ticks <= 1000
                or type(self.what_to_show) is not str
                or self.what_to_show not in {"TRADES", "BID_ASK"}
                or type(self.use_rth) is not bool
                or type(self.ignore_size) is not bool
                or type(self.done) is not bool
                or type(self.received_count) is not int or self.received_count < 0
                or end_at.microsecond != 0
                or completed < end_at):
            raise ValueError("invalid historical tick receipt envelope")
        row_type = HistoricalLastTick if self.what_to_show == "TRADES" else HistoricalBidAskTick
        if any(type(row) is not row_type for row in self.rows):
            raise ValueError("historical tick callback family mismatch")
        if any((row.con_id, row.request_id, row.ordinal)
               != (identity.con_id, self.request_id, ordinal)
               for ordinal, row in enumerate(self.rows)):
            raise ValueError("foreign or out-of-order historical tick")
        if self.received_count != len(self.rows):
            raise ValueError("historical tick count mismatch")
        if any(row.time > end_at.timestamp() for row in self.rows):
            raise ValueError("historical tick is newer than request cutoff")
        if any(current.time < previous.time
               for previous, current in zip(self.rows, self.rows[1:])):
            raise ValueError("descending historical tick timestamp")
        excess = self.received_count - self.number_of_ticks
        if (excess > 0 and any(row.time != self.rows[0].time
                               for row in self.rows[:excess + 1])):
            raise ValueError("historical tick over-return spans multiple seconds")
        if self.status == "COMPLETE":
            if (self.done is not True or self.timeout_source is not None
                    or self.error_code is not None):
                raise ValueError("complete historical tick receipt is ambiguous")
        elif self.done:
            raise ValueError("failed historical tick receipt cannot be done")
        if self.status == "TIMEOUT":
            if type(self.timeout_source) is not str or not self.timeout_source:
                raise ValueError("timeout source is required")
        elif self.timeout_source is not None:
            raise ValueError("unexpected timeout source")
        if self.status == "ERROR":
            if type(self.error_code) is not int:
                raise ValueError("error code is required")
        elif self.error_code is not None:
            raise ValueError("unexpected error code")

    @property
    def completed(self) -> bool:
        return self.status == "COMPLETE" and self.done


@dataclass(frozen=True)
class HaltResumeEvidenceReceipt:
    """Paired completed TRADES/BID_ASK receipts; never entry authority."""

    trades: HistoricalTickReceipt
    bid_ask: HistoricalTickReceipt

    def __post_init__(self) -> None:
        if (type(self.trades) is not HistoricalTickReceipt
                or type(self.bid_ask) is not HistoricalTickReceipt
                or not self.trades.completed or not self.bid_ask.completed
                or self.trades.what_to_show != "TRADES"
                or self.bid_ask.what_to_show != "BID_ASK"
                or self.trades.number_of_ticks != self.bid_ask.number_of_ticks
                or self.trades.use_rth != self.bid_ask.use_rth
                or self.trades.ignore_size is not False
                or self.bid_ask.ignore_size is not False
                or self.trades.request_id == self.bid_ask.request_id
                or self.trades.contract_identity != self.bid_ask.contract_identity
                or self.trades.client_id != self.bid_ask.client_id
                or self.trades.connection_epoch != self.bid_ask.connection_epoch
                or self.trades.end_at_utc != self.bid_ask.end_at_utc
                or not self.trades.rows or not self.bid_ask.rows):
            raise ValueError("unbound halt/resume evidence receipts")

    @property
    def end_at_utc(self) -> datetime:
        return self.trades.end_at_utc

    @property
    def completed_at_utc(self) -> datetime:
        return max(self.trades.completed_at_utc, self.bid_ask.completed_at_utc)

    @property
    def contract_identity(self) -> CandidateIdentity:
        return self.trades.contract_identity
