from datetime import date, datetime, timedelta, timezone
from dataclasses import replace
import pytest
from src.strategies.regime_adaptive_meta_allocator.macro_regimes import METHODS, MacroObservation, macro_state

NOW = datetime(2026, 12, 10, 16, tzinfo=timezone.utc)
QUAD = ('GROWTH_UP_INFLATION_DOWN','GROWTH_UP_INFLATION_UP','GROWTH_DOWN_INFLATION_UP','GROWTH_DOWN_INFLATION_DOWN')
CASES = {
    'CREDIT_WIDENING': ('HY_OAS_WEEKLY_BPS', (315, 340), 'RISK_OFF'),
    'CREDIT_NARROWING': ('HY_OAS_WEEKLY_BPS', (340, 310), 'RISK_ON'),
    'CURVE_INVERSION': ('UST_10Y_MINUS_3M_MONTHLY_PP', (.04,-.03), 'RISK_OFF'),
    'CURVE_NORMALIZATION': ('UST_10Y_MINUS_3M_MONTHLY_PP', (-.04,.03), 'NEUTRAL'),
    'FINANCIAL_CONDITIONS_TIGHT': ('NFCI_WEEKLY', (.2,.4), 'RISK_OFF'),
    'FINANCIAL_CONDITIONS_LOOSE': ('NFCI_WEEKLY', (-.1,-.3), 'RISK_ON'),
    'POLICY_TIGHTENING': ('FED_TARGET_UPPER_EOM_PCT', (4.25,4.5), 'RISK_OFF'),
    'POLICY_EASING': ('FED_TARGET_UPPER_EOM_PCT', (4.25,4.), 'NEUTRAL'),
    'LABOR_SAHM_TRIGGER': ('SAHM_REALTIME_MONTHLY_PP', (.49,.50), 'RISK_OFF'),
}


def pair(series, values):
    dates = ((date(2026,11,27), date(2026,12,4)) if 'WEEKLY' in series
             else (date(2026,10,31), date(2026,11,30)))
    return tuple(MacroObservation(series, day, NOW-timedelta(days=1), v, 'fixture:'+series)
                 for day,v in zip(dates,values))


def macro_example(method):
    if method in QUAD:
        g = (2,3) if 'GROWTH_UP' in method else (3,2)
        i = (2,3) if 'INFLATION_UP' in method else (3,2)
        return pair('INDPRO_YOY_PCT',g) + pair('CPI_YOY_PCT',i)
    series,values,_ = CASES[method]
    return pair(series,values)


@pytest.mark.parametrize('method', sorted(METHODS))
def test_active_and_unavailable(method):
    state = dict(zip(QUAD, ('RISK_ON','NEUTRAL','RISK_OFF','RISK_OFF'))).get(method)
    expected = state if state else CASES[method][2]
    panel = macro_example(method)
    assert macro_state(method,panel,as_of=NOW) == expected
    assert macro_state(method,panel[:-1],as_of=NOW) is None
    assert macro_state(method,panel,as_of=NOW+timedelta(days=90)) is None


def test_revisions_are_causal_and_ambiguous_values_fail_closed():
    method = 'CURVE_INVERSION'
    rows = macro_example(method)
    rev = replace(rows[-1],value=.1, known_at=NOW+timedelta(seconds=30))
    assert macro_state(method,(*rows,rev),as_of=NOW) == 'RISK_OFF'
    assert macro_state(method,(*rows,rev),as_of=rev.known_at) is None
    conflict = replace(rows[-1],value=-.4)
    assert macro_state(method,(*rows,conflict),as_of=NOW) is None


def test_nonconsecutive_or_unmatched_periods_cannot_activate():
    p = macro_example(QUAD[0])
    assert macro_state(QUAD[0], (replace(p[0],period_end=date(2026,9,30)),*p[1:]), as_of=NOW) is None
    assert macro_state(QUAD[0], (*p[:2],replace(p[2],period_end=date(2026,9,30)),
                                 replace(p[3],period_end=date(2026,10,31))), as_of=NOW) is None


def test_malformed_numeric_and_method_fail_closed():
    rows = macro_example('POLICY_EASING')
    assert macro_state([],rows,as_of=NOW) is None
    assert macro_state('POLICY_EASING',(rows[0],replace(rows[1],value=10**1000)),as_of=NOW) is None
