"""Issuer classifications supplied by a point-in-time GICS research data feed."""
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class IssuerSector:
    issuer_cik: int
    con_id: int
    gics_sector: int
    known_at: datetime
    effective_at: date
    source: str


# The standard operating free cash flow ceiling currently applies to these sectors.
# Financials and Real Estate need industry-specific measurement and valuation.
_OPERATING_SECTORS = frozenset({10, 15, 20, 25, 30, 35, 45, 50, 55})


def supports_operating_cash_model(receipt, *, issuer_cik, con_id, as_of):
    return (isinstance(receipt, IssuerSector) and isinstance(as_of, datetime)
            and as_of.utcoffset() is not None
            and type(receipt.issuer_cik) is int and receipt.issuer_cik == issuer_cik > 0
            and type(receipt.con_id) is int and receipt.con_id == con_id > 0
            and isinstance(receipt.known_at, datetime) and receipt.known_at.utcoffset() is not None
            and receipt.known_at <= as_of and type(receipt.effective_at) is date
            and receipt.effective_at <= as_of.astimezone(ZoneInfo("America/New_York")).date()
            and type(receipt.gics_sector) is int and receipt.gics_sector in _OPERATING_SECTORS
            and isinstance(receipt.source, str) and bool(receipt.source.strip()))
