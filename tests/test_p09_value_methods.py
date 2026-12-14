from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.strategies.common.candles.candle_types import Candle
from src.strategies.range_bound_fade.value import RangeVolumeProfile, VALUE_METHODS, detect_value


def value_fixture(method, side, start=None):
    start = start or datetime(2026, 12, 10, 14, 30, tzinfo=timezone.utc)
    def candle(o, h, l, c, volume=100):
        return Candle(o, h, l, c, volume)
    center, offset = (9.45, .005) if method == "BOLLINGER_SECOND_TEST" else (10., .025)
    formation = [candle(center, 11 if i%2 else 10.98, 9.02 if i%2 else 9,
                        center + (offset if i%2 else -offset)) for i in range(20)]
    if method == "BOLLINGER_SECOND_TEST":
        suffix = [candle(9.35,9.4,9.21,9.22), candle(9.25,10.3,9.23,10.25),
                  candle(9.7,9.8,9.20,9.4), candle(9.5,10.5,9.35,10.4)]
    elif method == "RSI_PRICE_DIVERGENCE":
        suffix = [candle(9.2,9.3,8.90,8.95), candle(9.1,9.5,9.,9.45),
                  candle(9.24,9.26,8.83,9.07), candle(9.15,9.6,9.05,9.50)]
    elif method in ("RSI_EXTREME_EXIT", "STOCHASTIC_EXTREME_EXIT"):
        suffix = [candle(9.4,9.5,8.85,8.95), candle(9.1,9.7,9.,9.67)]
    elif method == "BOLLINGER_BAND_REENTRY":
        suffix = [candle(9.7,9.9,9.2,9.8), candle(9.82,9.98,9.5,9.963)]
    elif method == "VWAP_DEVIATION_REENTRY":
        suffix = [candle(9.7,9.9,9.2,9.8), candle(9.82,9.997,9.5,9.995)]
    else:
        suffix = [candle(9.8,9.9,9.4,9.55 if "REJECTION" in method else 9.45),
                  candle(9.58,9.7,9.52,9.68)]
    bars = formation + suffix
    if side == "SHORT":
        bars = [candle(20-b.open,20-b.low,20-b.high,20-b.close,b.volume) for b in bars]
    bars = tuple(replace(b,timestamp=start+timedelta(minutes=i)) for i,b in enumerate(bars))
    profile = RangeVolumeProfile("TEST", 1, start, start+timedelta(minutes=20), start+timedelta(minutes=20),
                                 .5, ((9, 100),(9.5,400),(10,1000),(10.5,400),(11,100)))
    return bars, ((9.,11.),)*len(bars), profile


@pytest.mark.parametrize("method", sorted(VALUE_METHODS))
@pytest.mark.parametrize("side", ["LONG","SHORT"])
def test_distinct_value_fades_require_confirming_close(method, side):
    bars,bounds,profile = value_fixture(method,side)
    levels = detect_value(method,side,bars,bounds,profile)
    assert levels is not None
    trigger,stop,target = levels
    if side == "LONG":
        assert stop < trigger < bars[-1].close < target
    else:
        assert stop > trigger > bars[-1].close > target
    assert not detect_value(method,side,(*bars[:-1],replace(bars[-1],close=bars[-1].open)),bounds,profile)


@pytest.mark.parametrize("fault", ["late","missing_bin","wrong_total","future_period","tied_poc"])
def test_profiles_require_complete_causal_at_price_data(fault):
    method = "PROFILE_VALUE_EDGE_REJECTION"
    bars,bounds,profile = value_fixture(method,"LONG")
    if fault == "late":
        profile = replace(profile, received_at=profile.received_at+timedelta(seconds=1))
    elif fault == "missing_bin":
        profile = replace(profile, bins=profile.bins[:1]+profile.bins[2:])
    elif fault == "wrong_total":
        profile = replace(profile, bins=profile.bins[:-1]+((11,19),))
    elif fault == "future_period":
        profile = replace(profile, end=profile.end+timedelta(minutes=1))
    else:
        profile = replace(profile, bins=((9,100),(9.5,800),(10,800),(10.5,200),(11,100)))
    assert not detect_value(method,"LONG",bars,bounds,profile)

@pytest.mark.parametrize("method", sorted(VALUE_METHODS))
@pytest.mark.parametrize("side", ["SHORT", "LONG"])
def test_confirmation_bar_cannot_touch_invalidation_or_consume_objective(method,side):
    bars,bounds,profile = value_fixture(method,side)
    _, stop, target = detect_value(method,side,bars,bounds,profile)
    for field, price in (("low",stop),("high",target)) if side == "LONG" else (("high",stop),("low",target)):
        altered = (*bars[:-1], replace(bars[-1], **{field:price}))
        assert detect_value(method,side,altered,bounds,profile) is None
