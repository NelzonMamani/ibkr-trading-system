"""Immutable broker facts for one nonbinding account-wide open-order read."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class BrokerOpenOrderRow:
    account: str
    con_id: int
    symbol: str
    order_id: int
    client_id: int
    perm_id: int
    parent_id: int
    order_ref: str
    action: str
    order_type: str
    status: str
    total_quantity: Decimal
    stop_price: Decimal | None
    # Optional wire-confirmed quantities for the exact row during this read.
    filled_quantity: Decimal | None = None
    remaining_quantity: Decimal | None = None


@dataclass(frozen=True)
class BrokerOpenOrderResult:
    rows: tuple[BrokerOpenOrderRow, ...] = ()
    status: str = "UNAVAILABLE"
    account: str | None = None
    completed_at: datetime | None = None
    scope_identity: tuple[int, int, int] | None = None
