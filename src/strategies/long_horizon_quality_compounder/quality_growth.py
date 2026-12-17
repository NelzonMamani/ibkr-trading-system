"""Four-year screens on comparable, split-adjusted annual statements, oldest first.

Dollar facts must use a consistent unit; share counts use a consistent share unit.
Capex, dividends paid and repurchases use positive cash-outflow magnitudes. All
thresholds below are explicit research defaults. The caller verifies filings,
issuer and publication times before calling detect.
"""
from collections.abc import Mapping
from math import isfinite


def _finite_number(value):
    try:
        return type(value) in (int, float) and isfinite(value)
    except OverflowError:
        return False


def _compounds(values, rate):
    """Three consecutive positive growth intervals plus a three-year hurdle."""
    return (all(_finite_number(value) for value in values)
            and values[0] > 0 and all(b > a for a, b in zip(values, values[1:]))
            and values[-1] >= values[0] * (1 + rate)**3)


def _incremental_roic(rows):
    capital = [r["invested_capital"] for r in rows]
    profits = [r["nopat"] for r in rows]
    return (min(capital) > 0 and min(profits) > 0 and capital[-1] >= 1.10 * capital[0]
            and (profits[-1] - profits[0]) >= .15 * (capital[-1] - capital[0]))


def _productive_reinvestment(rows):
    if not _incremental_roic(rows):
        return False
    for prior, current in zip(rows, rows[1:]):
        if min(current["capex"], current["depreciation"]) < 0:
            return False
        reinvested = (current["capex"] - current["depreciation"]
                      + current["noncash_working_capital"] - prior["noncash_working_capital"])
        if not .20 * current["nopat"] <= reinvested <= current["nopat"]:
            return False
    return True


def _per_share(rows, metric):
    shares = [r["diluted_shares"] for r in rows]
    if min(shares) <= 0:
        return False
    if metric == "EPS_PER_SHARE_COMPOUNDING":
        amounts = [r["net_income"] for r in rows]
    else:
        if any(r["capex"] < 0 for r in rows):
            return False
        amounts = [r["operating_cash_flow"] - r["capex"] for r in rows]
    # Require growth in the business as well as in the shareholder's claim.
    if amounts[-1] <= amounts[0]:
        return False
    try:
        per_share = [amount / count for amount, count in zip(amounts, shares)]
    except OverflowError:
        return False
    return _compounds(per_share, .08)


def _margin_resilience(rows):
    revenues = [r["revenue"] for r in rows]
    if not _compounds(revenues, .05):
        return False
    margins = [r["gross_profit"]/r["revenue"] for r in rows]
    return (min(margins) > 0 and max(margins) <= 1
            and min(margins) >= margins[0] - .02 and margins[-1] >= margins[0] - .005)


def _funded_payout(rows, buyback):
    if any(r["diluted_shares"] <= 0 or min(r["capex"], r["repurchases"], r["dividends_paid"]) < 0
           for r in rows):
        return False
    for r in rows[1:]:
        cash = r["operating_cash_flow"] - r["capex"]
        if cash <= 0 or r["repurchases"] + r["dividends_paid"] > cash:
            return False
    if buyback:
        return (all(r["repurchases"] > 0 for r in rows[1:])
                and all(a["diluted_shares"] > b["diluted_shares"] for a,b in zip(rows, rows[1:]))
                and rows[-1]["diluted_shares"] <= .97 * rows[0]["diluted_shares"])
    return _compounds([r["dividends_paid"]/r["diluted_shares"] for r in rows], .05)


REQUIREMENTS = {
    "INCREMENTAL_ROIC": ("invested_capital", "nopat"),
    "PRODUCTIVE_REINVESTMENT": ("invested_capital", "nopat", "capex", "depreciation", "noncash_working_capital"),
    "DURABLE_REVENUE_GROWTH": ("revenue",),
    "EPS_PER_SHARE_COMPOUNDING": ("net_income", "diluted_shares"),
    "FCF_PER_SHARE_COMPOUNDING": ("operating_cash_flow", "capex", "diluted_shares"),
    "MARGIN_RESILIENCE": ("revenue", "gross_profit"),
    "FUNDED_SHARE_RETIREMENT": ("operating_cash_flow", "capex", "repurchases", "dividends_paid", "diluted_shares"),
    "COVERED_DIVIDEND_GROWTH": ("operating_cash_flow", "capex", "repurchases", "dividends_paid", "diluted_shares"),
}
METHODS = frozenset(REQUIREMENTS)


def detect(method, filings):
    if method not in METHODS or len(filings) < 4:
        return False
    rows = filings[-4:]
    for row in rows:
        if not isinstance(row, Mapping):
            return False
        for key in REQUIREMENTS[method]:
            if not _finite_number(row.get(key)):
                return False
    if method == "INCREMENTAL_ROIC":
        return _incremental_roic(rows)
    if method == "PRODUCTIVE_REINVESTMENT":
        return _productive_reinvestment(rows)
    if method == "DURABLE_REVENUE_GROWTH":
        return _compounds([r["revenue"] for r in rows], .08)
    if method in ("EPS_PER_SHARE_COMPOUNDING", "FCF_PER_SHARE_COMPOUNDING"):
        return _per_share(rows, method)
    if method == "MARGIN_RESILIENCE":
        return _margin_resilience(rows)
    return _funded_payout(rows, buyback=method == "FUNDED_SHARE_RETIREMENT")
