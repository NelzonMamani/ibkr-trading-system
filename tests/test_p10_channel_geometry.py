from dataclasses import replace
from statistics import fmean, pstdev

import pytest

from src.strategies.common.candles.candle_types import Candle
from src.strategies.support_resistance_channel.geometry import GEOMETRY_METHODS, channel_bounds


def oscillations(slope=0):
    offsets = (2, 0, 1, 3, 0, 2, 3, 0, 1, 2)
    return [Candle(10 + d + i * slope, 11 + d + i * slope,
                   9 + d + i * slope, 10.5 + d + i * slope, 100)
            for i, d in enumerate(offsets)]


@pytest.mark.parametrize("method", sorted(GEOMETRY_METHODS))
def test_formation_extremes_frozen_before_trigger(method):
    slope = {"ASCENDING": .1, "DESCENDING": -.1}.get(method, 0)
    formation = oscillations(slope)
    bounds = channel_bounds(method, formation + [None], len(formation))
    assert bounds is not None
    changed = channel_bounds(method, formation + [Candle(8, 999, 1, 7, 100), None], len(formation))
    assert changed[:-1] == bounds
    if method in {"ASCENDING", "DESCENDING"}:
        assert bounds[-1][0] - bounds[-2][0] == pytest.approx(slope)
        assert bounds[-1][1] - bounds[-2][1] == pytest.approx(slope)
    if method in {"HORIZONTAL", "DONCHIAN"}:
        assert bounds[-1] == (9, 14)


def test_one_off_extremes_cannot_define_tested_rectangle():
    formation = oscillations()
    formation[3] = replace(formation[3], high=22)
    assert channel_bounds("HORIZONTAL", formation + [None], len(formation)) is None
    assert channel_bounds("DONCHIAN", formation + [None], len(formation))[-1] == (9, 22)


def test_regression_uses_dispersion_of_residuals():
    formation = oscillations(.25)
    rails = channel_bounds("REGRESSION", formation + [None], len(formation))
    centers = [(hi + lo) / 2 for lo, hi in rails]
    slope = centers[1] - centers[0]
    residuals = [bar.close - centers[i] for i, bar in enumerate(formation)]
    assert sum(residuals) == pytest.approx(0, abs=1e-10)
    assert sum(i * d for i, d in enumerate(residuals)) == pytest.approx(0, abs=1e-10)
    assert rails[-1][1] - rails[-1][0] == pytest.approx(4 * pstdev(residuals))
    assert centers[-1] == pytest.approx(centers[0] + len(formation) * slope)


def test_envelopes_measure_different_kinds_of_dispersion():
    formation = oscillations()
    formation[-1] = replace(formation[-1], high=30)
    sizes = {method: channel_bounds(method, formation + [None], len(formation))[-1]
             for method in ("ATR_ENVELOPE", "BOLLINGER")}
    tr = [max(bar.high, prev.close) - min(bar.low, prev.close)
          for prev, bar in zip(formation, formation[1:])]
    assert sizes["ATR_ENVELOPE"][1] - sizes["ATR_ENVELOPE"][0] == pytest.approx(3 * fmean(tr))
    assert sizes["BOLLINGER"][1] - sizes["BOLLINGER"][0] == pytest.approx(4 * pstdev(b.close for b in formation))


@pytest.mark.parametrize("method", sorted(GEOMETRY_METHODS))
def test_invalid_formation_and_missing_trigger_rejected(method):
    bars = oscillations()
    assert channel_bounds(method, bars, len(bars)) is None
    assert channel_bounds(method, bars, 4) is None
    assert channel_bounds(method, [replace(bars[0], low=float("nan")), *bars[1:]], 8) is None


def test_pivot_channels_reject_wrong_orientation_and_broken_support():
    formation = oscillations(.1)
    assert channel_bounds("DESCENDING", formation + [None], len(formation)) is None
    formation[0] = replace(formation[0], low=6)
    assert channel_bounds("ASCENDING", formation + [None], len(formation)) is None


def test_raff_width_is_extreme_high_or_low_distance_from_close_regression():
    formation = oscillations(.25)
    formation[3] = replace(formation[3], high=18)
    bars = formation + [None]
    raff = channel_bounds("RAFF_REGRESSION", bars, len(formation))
    residual = channel_bounds("REGRESSION", bars, len(formation))
    for (lo, hi), (rlo, rhi) in zip(raff, residual):
        assert lo + hi == pytest.approx(rlo + rhi)
        assert hi - lo > rhi - rlo
    assert raff[3][1] == pytest.approx(18)
    assert all(lo <= bar.low and hi >= bar.high for bar, (lo, hi) in zip(formation, raff))
