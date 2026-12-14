"""Reassess the original operating-company thesis using two distinct annual reports."""
from dataclasses import dataclass

from . import quality_fundamentals, quality_growth
from .statements import Statement, validated_years

# Full fields across the lookback are deliberately required for negative evidence.
_REQUIREMENTS = {
    'GROSS_PROFITABILITY': (3, 'gross_profit total_assets'),
    'OPERATING_PROFIT_TO_BOOK': (3, 'revenue cost_of_goods_sold selling_general_admin interest_expense book_equity minority_interest'),
    'PERSISTENT_ROE': (4, 'net_income common_equity'),
    'PERSISTENT_ROA': (4, 'net_income total_assets'),
    'CASH_CONVERSION': (3, 'operating_cash_flow net_income'),
    'LOW_ACCRUALS': (4, 'operating_cash_flow net_income total_assets'),
    'POSITIVE_FREE_CASH_FLOW': (3, 'operating_cash_flow capex'),
    'BALANCE_SHEET_STRENGTH': (3, 'total_debt cash operating_cash_flow'),
    'INTEREST_COVERAGE': (3, 'operating_income interest_expense'),
    'STABLE_OPERATING_MARGIN': (3, 'operating_income revenue'),
    'STABLE_EPS_GROWTH': (6, 'net_income diluted_shares'),
    'PIOTROSKI_STRENGTH': (3, 'net_income total_assets operating_cash_flow long_term_debt current_assets current_liabilities equity_issuance gross_profit revenue'),
}


@dataclass(frozen=True)
class StatementThesis:
    statements: tuple[Statement, ...]


def _verdict(method, years):
    if method in quality_growth.METHODS:
        span, keys = 4, quality_growth.REQUIREMENTS[method]
        screen = quality_growth.detect
    elif method in _REQUIREMENTS:
        span, fields = _REQUIREMENTS[method]
        keys = fields.split()
        screen = quality_fundamentals.detect
    else:
        return None
    if len(years) < span or any(any(key not in y for key in keys) for y in years[-span:]):
        return None
    return screen(method, years)


def statement_thesis_failed(position, thesis, as_of):
    if not isinstance(thesis, StatementThesis) or not position.entry_accession:
        return False
    statements = thesis.statements
    def years(at):
        return validated_years(statements, issuer_cik=position.issuer_cik, as_of=at)

    if not years(as_of) or _verdict(position.method, years(position.entered_at)) is not True:
        return False
    known = [s for s in statements if s.known_at <= as_of]
    original = max((s for s in known if s.known_at <= position.entered_at),
                   key=lambda s: (s.period_end,s.known_at))
    if original.accession != position.entry_accession:
        return False
    later = {}
    for s in known:
        if s.period_end > original.period_end:
            later.setdefault(s.period_end, []).append(s)
    if len(later) < 2:
        return False
    for end in sorted(later)[-2:]:
        versions = later[end]
        first = min(versions, key=lambda s: s.known_at)
        last = max(versions, key=lambda s: s.known_at)
        if first.form.endswith('/A') or first.known_at <= position.entered_at:
            return False
        # A later restatement may change the result, but cannot create a second
        # distinct annual report. Each test uses only information available then.
        at_filing = [s for s in known if s.period_end <= end]
        reviewed = validated_years(at_filing, issuer_cik=position.issuer_cik, as_of=last.known_at)
        if _verdict(position.method, reviewed) is not False:
            return False
    return True
