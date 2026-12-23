"""Long-horizon operating company screens. Thresholds are project hypotheses."""
from math import isfinite
from statistics import pstdev

METHODS = frozenset({
    'GROSS_PROFITABILITY', 'PERSISTENT_ROE', 'PERSISTENT_ROA', 'CASH_CONVERSION',
    'LOW_ACCRUALS', 'POSITIVE_FREE_CASH_FLOW', 'BALANCE_SHEET_STRENGTH',
    'INTEREST_COVERAGE', 'STABLE_OPERATING_MARGIN', 'STABLE_EPS_GROWTH',
    'PIOTROSKI_STRENGTH', 'OPERATING_PROFIT_TO_BOOK',
})


def _ratio(num, den):
    if not isfinite(num) or not isfinite(den) or den <= 0:
        raise ValueError('invalid ratio input')
    ratio = num / den
    if not isfinite(ratio):
        raise ValueError('non-finite ratio')
    return ratio


def _piotroski(a, b, c):
    roa = _ratio(c['net_income'], b['total_assets'])
    before = _ratio(b['net_income'], a['total_assets'])
    cfo = _ratio(c['operating_cash_flow'], b['total_assets'])
    lev = _ratio(c['long_term_debt'], (b['total_assets']+c['total_assets'])/2)
    prev_lev = _ratio(b['long_term_debt'], (a['total_assets']+b['total_assets'])/2)
    if min(b['long_term_debt'], c['long_term_debt'], c['equity_issuance']) < 0:
        return False
    signals = (
        roa > 0, cfo > 0, roa > before, cfo > roa, lev < prev_lev,
        _ratio(c['current_assets'],c['current_liabilities']) > _ratio(b['current_assets'],b['current_liabilities']),
        c['equity_issuance'] == 0,
        _ratio(c['gross_profit'],c['revenue']) > _ratio(b['gross_profit'],b['revenue']),
        _ratio(c['revenue'],b['total_assets']) > _ratio(b['revenue'],a['total_assets']),
    )
    return sum(signals) >= 8


def detect(method, filings):
    if method not in METHODS or not filings:
        return False
    try:
        if method == 'PIOTROSKI_STRENGTH':
            return len(filings) >= 3 and _piotroski(*filings[-3:])
        if method == 'STABLE_EPS_GROWTH':
            if len(filings) < 6:
                return False
            eps = [_ratio(f['net_income'], f['diluted_shares']) for f in filings[-6:]]
            growth = [_ratio(new, old)-1 for old,new in zip(eps,eps[1:])]
            return min(eps) > 0 and min(growth) >= 0 and sum(growth)/len(growth) >= .03 and pstdev(growth) <= .10
        if len(filings) < 3:
            return False
        rows = filings[-3:]
        if method == 'OPERATING_PROFIT_TO_BOOK':
            # Annual operating-profitability construction. The floor is our
            # own screen; exact peer breakpoints require a historical universe.
            for f in rows:
                expenses = (f['cost_of_goods_sold'], f['selling_general_admin'], f['interest_expense'])
                if min(expenses) < 0 or f['revenue'] <= 0 or f['minority_interest'] < 0 or f['book_equity'] <= 0:
                    return False
                if _ratio(f['revenue']-sum(expenses), f['book_equity']+f['minority_interest']) < .15:
                    return False
            return True
        if method == 'GROSS_PROFITABILITY':
            return all(_ratio(f['gross_profit'],f['total_assets']) >= .30 for f in rows)
        if method in ('PERSISTENT_ROE','PERSISTENT_ROA','LOW_ACCRUALS'):
            if len(filings) < 4:
                return False
            for old, f in zip(filings[-4:-1], rows):
                key = 'common_equity' if method == 'PERSISTENT_ROE' else 'total_assets'
                if min(old[key], f[key]) <= 0:
                    return False
                average = (old[key]+f[key])/2
                if method == 'LOW_ACCRUALS':
                    if f['net_income'] <= 0 or _ratio(f['net_income'] - f['operating_cash_flow'], average) > .03:
                        return False
                elif _ratio(f['net_income'], average) < (.15 if key == 'common_equity' else .08):
                    return False
            return True
        if method == 'CASH_CONVERSION':
            return all(_ratio(f['operating_cash_flow'],f['net_income']) >= 1 for f in rows)
        if method == 'POSITIVE_FREE_CASH_FLOW':
            return all(f['operating_cash_flow'] > f['capex'] >= 0 for f in rows)
        if method == 'BALANCE_SHEET_STRENGTH':
            return all(min(f['total_debt'],f['cash']) >= 0 and
                       _ratio(f['total_debt']-f['cash'],f['operating_cash_flow']) <= 2 for f in rows)
        if method == 'INTEREST_COVERAGE':
            return all(f['operating_income'] > 0 and f['interest_expense'] >= 0 and
                       f['operating_income'] >= 5*f['interest_expense'] for f in rows)
        margins = [_ratio(f['operating_income'],f['revenue']) for f in rows]
        return min(margins) >= .10 and pstdev(margins) <= .025
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return False
