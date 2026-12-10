"""As-of classification of observed US macro data for offline strategy allocation.

Growth and inflation are changes in trailing twelve-month rates, not surprises
relative to consensus. Except for Chicago NFCI and real-time Sahm thresholds,
cutoffs and mappings to US-equity risk are research policy choices.
"""
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class MacroObservation:
    series: str
    period_end: date
    known_at: datetime
    value: float
    source: str


# Monthly series use the civil month-end (including weekend dates) for the
# reporting period. Weekly records use the Friday ending a reporting week.
_QUADRANTS = {
    'GROWTH_UP_INFLATION_DOWN': ((1, -1), 'RISK_ON'),
    'GROWTH_UP_INFLATION_UP': ((1, 1), 'NEUTRAL'),
    'GROWTH_DOWN_INFLATION_UP': ((-1, 1), 'RISK_OFF'),
    'GROWTH_DOWN_INFLATION_DOWN': ((-1, -1), 'RISK_OFF'),
}
_SERIES = {
    'CREDIT_WIDENING': ('HY_OAS_WEEKLY_BPS', 'RISK_OFF'),
    'CREDIT_NARROWING': ('HY_OAS_WEEKLY_BPS', 'RISK_ON'),
    'CURVE_INVERSION': ('UST_10Y_MINUS_3M_MONTHLY_PP', 'RISK_OFF'),
    'CURVE_NORMALIZATION': ('UST_10Y_MINUS_3M_MONTHLY_PP', 'NEUTRAL'),
    'FINANCIAL_CONDITIONS_TIGHT': ('NFCI_WEEKLY', 'RISK_OFF'),
    'FINANCIAL_CONDITIONS_LOOSE': ('NFCI_WEEKLY', 'RISK_ON'),
    'POLICY_TIGHTENING': ('FED_TARGET_UPPER_EOM_PCT', 'RISK_OFF'),
    'POLICY_EASING': ('FED_TARGET_UPPER_EOM_PCT', 'NEUTRAL'),
    'LABOR_SAHM_TRIGGER': ('SAHM_REALTIME_MONTHLY_PP', 'RISK_OFF'),
}
METHODS = frozenset(_QUADRANTS) | frozenset(_SERIES)
_WEEKLY = {'HY_OAS_WEEKLY_BPS', 'NFCI_WEEKLY'}


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _latest_pair(panel, series, as_of):
    """Match two consecutive periods using only their latest known vintages."""
    revisions = {}
    local_date = as_of.astimezone(ZoneInfo('America/New_York')).date()
    weekly = series in _WEEKLY
    for row in panel:
        if not isinstance(row, MacroObservation):
            return None
        if row.series != series:
            continue
        if not _aware(row.known_at):
            return None
        if row.known_at > as_of:
            continue
        end = row.period_end
        if (type(end) is not date or end > row.known_at.astimezone(ZoneInfo('America/New_York')).date()
                or type(row.value) not in (int,float) or abs(row.value) > 1e15 or not isfinite(row.value)
                or not isinstance(row.source, str) or not row.source.strip()):
            return None
        if (weekly and end.weekday() != 4) or (not weekly and end.day != monthrange(end.year,end.month)[1]):
            return None
        if series in ('HY_OAS_WEEKLY_BPS','FED_TARGET_UPPER_EOM_PCT') and row.value < 0:
            return None
        key = end, row.known_at
        if key in revisions and row != revisions[key]:
            return None
        revisions[key] = row
    ends = sorted({end for end, _ in revisions})[-2:]
    if len(ends) != 2 or (local_date-ends[1]).days > (18 if weekly else 65):
        return None
    gap = (ends[1]-ends[0]).days
    if (weekly and gap != 7) or (not weekly and not 28 <= gap <= 31):
        return None
    return tuple(revisions[max(key for key in revisions if key[0] == end)] for end in ends)


def _signed_change(a, b):
    return int(b > a) - int(b < a)


def macro_state(method, panel, *, as_of):
    """Return policy state for an active setup, None for inactive/unavailable input."""
    if not isinstance(method, str) or method not in METHODS or not _aware(as_of) or not isinstance(panel, (tuple,list)):
        return None
    if method in _QUADRANTS:
        growth = _latest_pair(panel, 'INDPRO_YOY_PCT', as_of)
        inflation = _latest_pair(panel, 'CPI_YOY_PCT', as_of)
        if not growth or not inflation or growth[-1].period_end != inflation[-1].period_end:
            return None
        observed = (_signed_change(growth[0].value, growth[1].value),
                    _signed_change(inflation[0].value, inflation[1].value))
        signs, state = _QUADRANTS[method]
        return state if observed == signs else None

    series, state = _SERIES[method]
    rows = _latest_pair(panel, series, as_of)
    if not rows:
        return None
    before, after = (row.value for row in rows)
    checks = {
        'CREDIT_WIDENING': after-before >= 25,
        'CREDIT_NARROWING': before-after >= 25,
        'CURVE_INVERSION': before >= 0 > after,
        'CURVE_NORMALIZATION': before < 0 <= after,
        'FINANCIAL_CONDITIONS_TIGHT': after > 0 and after > before,
        'FINANCIAL_CONDITIONS_LOOSE': after < 0 and after < before,
        'POLICY_TIGHTENING': after-before >= .25,
        'POLICY_EASING': before-after >= .25,
        'LABOR_SAHM_TRIGGER': before < .50 <= after,
    }
    return state if checks[method] else None
