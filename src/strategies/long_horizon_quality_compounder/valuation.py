"""Price discipline for a separately qualified profitable, durable business.

Thresholds are project assumptions for SIM. The strategy runner binds the
historical reference to the latest accession and public acceptance timestamp.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from statistics import median


METHODS = frozenset({
    "NORMALIZED_FCF_YIELD", "OWNER_EARNINGS_YIELD", "QUALITY_AT_FAIR_PRICE",
    "QUALITY_VALUATION_PULLBACK", "CONSERVATIVE_VALUE_DISCOUNT",
})


@dataclass(frozen=True)
class ValuationReference:
    con_id: int
    accession: str
    quoted_at: datetime
    known_at: datetime
    reference_ask: float
    currency: str = "USD"
    share_basis_verified: bool = False


def _finite_number(value):
    try:
        return type(value) in (float, int) and isfinite(value)
    except OverflowError:
        return False


def _positive(value):
    return _finite_number(value) and value > 0


def _aware(stamp):
    return isinstance(stamp, datetime) and stamp.utcoffset() is not None


def detect(method, years, price, context=None, *, con_id, as_of):
    """Use three filed years, positive underlying cash and latest diluted shares."""
    if (method not in METHODS or not _positive(price) or type(con_id) is not int
            or con_id <= 0 or not _aware(as_of) or len(years) < 3):
        return False
    shares = years[-1].get("diluted_shares")
    if not _positive(shares):
        return False
    owner_cash = []
    free_cash = []
    earnings = []
    for row in years[-3:]:
        cfo, capex = row.get("operating_cash_flow"), row.get("capex")
        income = row.get("net_income")
        if (not _positive(cfo) or not _finite_number(capex)
                or capex < 0 or not _positive(income)):
            return False
        if method == "OWNER_EARNINGS_YIELD":
            # Use only the issuer-disclosed annual sustaining expenditure on the
            # same filing as CFO. CFO already adjusts for noncash charges and
            # the period's changes in working capital.
            upkeep = row.get("reported_maintenance_capex")
            if not _finite_number(upkeep) or not 0 <= upkeep <= capex or upkeep >= cfo:
                return False
            owner_cash_per_share = (cfo - upkeep) / shares
            if not isfinite(owner_cash_per_share):
                return False
            owner_cash.append(owner_cash_per_share)
            continue

        if cfo <= capex:
            return False
        free_cash_per_share = (cfo - capex) / shares
        earnings_per_share = income / shares
        if not (isfinite(free_cash_per_share) and isfinite(earnings_per_share)):
            return False
        free_cash.append(free_cash_per_share)
        earnings.append(earnings_per_share)

    if method == "OWNER_EARNINGS_YIELD":
        return median(owner_cash) >= .06 * price and owner_cash[-1] >= .05 * price

    normalized_cash = median(free_cash)
    if method == "NORMALIZED_FCF_YIELD":
        return normalized_cash >= .05 * price and free_cash[-1] >= .04 * price
    if method == "CONSERVATIVE_VALUE_DISCOUNT":
        # Zero growth, 8% required return, 20% discount to estimated value.
        # Capitalize the weakest cash/earnings result in the three-year record.
        stressed_cash = min(*free_cash, *earnings)
        return price <= .8 * stressed_cash / .08

    fair = median(earnings) >= .05 * price and normalized_cash >= .04 * price
    if method == "QUALITY_AT_FAIR_PRICE":
        return fair
    return (fair and isinstance(context, ValuationReference)
            and type(context.con_id) is int and context.con_id == con_id
            and isinstance(context.accession, str) and bool(context.accession.strip())
            and context.currency == "USD" and context.share_basis_verified is True
            and _aware(context.quoted_at) and _aware(context.known_at)
            and context.quoted_at <= context.known_at < as_of
            and timedelta(days=5) <= as_of-context.quoted_at <= timedelta(days=90)
            and _positive(context.reference_ask) and price <= .9 * context.reference_ask)
