from dataclasses import dataclass, replace
from math import nan
import pytest
from src.strategies.trend_following_classic.structure import METHODS, detect


@dataclass(frozen=True)
class Bar:
    open: float
    high: float
    low: float
    close: float


def bar(close, high=None, low=None):
    return Bar(close, close+0.25 if high is None else high,
               close-0.25 if low is None else low, close)


def pattern(highs, lows):
    return ([bar(x) for x in (100, 104, 108, 112)] +
            [bar((h+l)/2, h, l) for h, l in zip(highs, lows)] + [bar(114)])


CASES = {
    "FLAG_CONTINUATION": pattern([113,112.5,112,111.5,111], [111,110.5,110,109.5,109]),
    "PENNANT_CONTINUATION": pattern([113,112.8,112.6,112.4,112.2], [109,109.3,109.5,109.8,110]),
    "RECTANGLE_CONTINUATION": pattern([113,113.1,113,113.1,113], [110,110.1,110,110.1,110]),
    "ASCENDING_TRIANGLE_CONTINUATION": pattern([113,113.1,113,113.1,113], [109,109.5,110,110.5,111]),
    "HIGHER_HIGH_HIGHER_LOW": [bar(x) for x in (101,105,103,101,104,108,106,103,105,109)],
    "RISING_TRENDLINE_BOUNCE": [bar(x) for x in (102,105,100,104,105,103,107,108,110)] + [bar(112,113,106)],
    "BREAKOUT_RETEST": [bar(100)]*6 + [bar(103), bar(101,102,100.2), bar(100.8), bar(104)],
    "ORDERLY_PULLBACK_BREAK": [bar(x) for x in (99,99,100,104,108,112,111,110,109,111)],
}


@pytest.mark.parametrize("method", sorted(METHODS))
def test_structure_requires_confirmed_close_and_valid_history(method):
    bars = CASES[method]
    assert detect(method, bars)
    failed = bar(98, high=130, low=97)
    assert not detect(method, [*bars[:-1], failed])  # wick crossing alone
    assert not detect(method, bars[:5])
    assert not detect(method, [*bars[:-1], replace(bars[-1], close=nan)])


def test_geometry_and_retest_are_distinct():
    for method in ("FLAG_CONTINUATION", "PENNANT_CONTINUATION", "RECTANGLE_CONTINUATION", "ASCENDING_TRIANGLE_CONTINUATION"):
        for other in ("FLAG_CONTINUATION", "PENNANT_CONTINUATION", "RECTANGLE_CONTINUATION", "ASCENDING_TRIANGLE_CONTINUATION"):
            assert detect(method, CASES[other]) == (method == other)
    rows = list(CASES["BREAKOUT_RETEST"])
    rows[-2] = bar(99)
    assert not detect("BREAKOUT_RETEST", rows)


def test_prior_mark_break_and_ambiguous_pivot_rejected():
    rows = list(CASES["HIGHER_HIGH_HIGHER_LOW"])
    rows[-2] = bar(109)
    assert not detect("HIGHER_HIGH_HIGHER_LOW", rows)
    rows = list(CASES["HIGHER_HIGH_HIGHER_LOW"])
    rows[5] = replace(rows[5], low=90)
    assert not detect("HIGHER_HIGH_HIGHER_LOW", rows)


@pytest.mark.parametrize("field", ("open", "high", "low", "close"))
def test_structure_refuses_unrepresentable_ohlc(field):
    rows = CASES["BREAKOUT_RETEST"]
    assert detect("BREAKOUT_RETEST", rows)

    malformed = [*rows[:-1], replace(rows[-1], **{field: 10**400})]
    assert detect("BREAKOUT_RETEST", malformed) is False
