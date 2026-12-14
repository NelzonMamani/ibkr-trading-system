from dataclasses import dataclass, replace

import pytest

from src.strategies.support_resistance_channel.boundary import BOUNDARY_METHODS, detect_boundary


@dataclass(frozen=True)
class Bar:
    open: float
    high: float
    low: float
    close: float
    volume: float = 100


def _mirror(bar):
    return Bar(200-bar.open, 200-bar.low, 200-bar.high, 200-bar.close, bar.volume)


_TOUCH = Bar(100.6, 101.2, 100.1, 100.9)
_SWEEP = Bar(100.6, 101.2, 99.3, 100.9)
_CONFIRM = Bar(100.9, 103.5, 100.7, 103)
_BOX = (100., 110.)
_PATH = {
    "BOUNDARY_REJECTION": [_TOUCH, _CONFIRM],
    "WICK_SWEEP_RECLAIM": [_SWEEP, _CONFIRM],
    "FAILED_CLOSE_REENTRY": [Bar(100.4, 100.6, 99., 99.4), Bar(99.5, 101.5, 99.2, 101.2), _CONFIRM],
    "LOW_VOLUME_SWEEP_RETEST": [_SWEEP, Bar(100.7, 101., 100.1, 100.5, 75), _CONFIRM],
    "DOUBLE_TEST_HOLD": [_TOUCH, Bar(100.9, 102.5, 100.8, 102.), _TOUCH, _CONFIRM],
    "BOUNDARY_VWAP_RECLAIM": [Bar(102., 103., 101.8, 102.7), _TOUCH, _CONFIRM],
}


def boundary_example(method, side):
    bars = _PATH[method]
    if side == "SHORT":
        return list(map(_mirror, bars)), [(90., 100.)] * len(bars)
    return list(bars), [_BOX] * len(bars)


@pytest.mark.parametrize("method", BOUNDARY_METHODS)
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_observed_entry_and_risk_levels(method, side):
    bars, rails = boundary_example(method, side)
    trigger, stop, target = detect_boundary(method, side, bars, rails)
    if side == "LONG":
        assert stop < trigger < bars[-1].close < target == 110
    else:
        assert stop > trigger > bars[-1].close > target == 90
    bars[-1] = replace(bars[-1], close=bars[-1].open)
    assert detect_boundary(method, side, bars, rails) is None


@pytest.mark.parametrize("method", BOUNDARY_METHODS)
@pytest.mark.parametrize("kind", ["stop_breach", "far_rail", "invalid_price", "mismatched"])
def test_rejects_unsound_or_ambiguous_evidence(method, kind):
    bars, rails = boundary_example(method, "LONG")
    if kind == "stop_breach":
        bars[-1] = replace(bars[-1], low=98)
    elif kind == "far_rail":
        bars[-1] = replace(bars[-1], high=111)
    elif kind == "invalid_price":
        bars[-1] = replace(bars[-1], volume=float("nan"))
    else:
        rails.pop()
    assert detect_boundary(method, "LONG", bars, rails) is None


def test_retest_needs_less_volume_and_narrower_spread_than_sweep():
    bars, rails = boundary_example("LOW_VOLUME_SWEEP_RETEST", "LONG")
    for invalid in [replace(bars[1], volume=100), replace(bars[1], high=103)]:
        assert detect_boundary("LOW_VOLUME_SWEEP_RETEST", "LONG", [bars[0], invalid, bars[2]], rails) is None


def test_sweep_requires_intrabar_reentry_and_closed_break_requires_later_reentry():
    bars, rails = boundary_example("FAILED_CLOSE_REENTRY", "LONG")
    assert detect_boundary("WICK_SWEEP_RECLAIM", "LONG", bars[:2], rails[:2]) is None
    bars[0] = _SWEEP
    assert detect_boundary("FAILED_CLOSE_REENTRY", "LONG", bars, rails) is None


def test_double_test_requires_separated_reaction():
    bars, rails = boundary_example("DOUBLE_TEST_HOLD", "LONG")
    bars[1] = _TOUCH
    assert detect_boundary("DOUBLE_TEST_HOLD", "LONG", bars, rails) is None


def test_session_vwap_depends_on_prior_session_volume_only():
    bars, rails = boundary_example("BOUNDARY_VWAP_RECLAIM", "LONG")
    prior = detect_boundary("BOUNDARY_VWAP_RECLAIM", "LONG", bars, rails)
    bars[-1] = replace(bars[-1], volume=1e6)
    assert prior == detect_boundary("BOUNDARY_VWAP_RECLAIM", "LONG", bars, rails)
    bars[0] = Bar(105, 107, 104, 106, 1000)
    assert detect_boundary("BOUNDARY_VWAP_RECLAIM", "LONG", bars, rails) is None


def test_unrepresentably_large_receipt_is_rejected():
    bars, rails = boundary_example("BOUNDARY_REJECTION", "LONG")
    bars[-1] = replace(bars[-1], high=10**1000)
    assert detect_boundary("BOUNDARY_REJECTION", "LONG", bars, rails) is None
