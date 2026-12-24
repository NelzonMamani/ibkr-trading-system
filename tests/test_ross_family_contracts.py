"""Real detector implementations with controlled bars. No execution or broker."""
from datetime import datetime, timedelta, timezone
from dataclasses import replace

import pytest

from src.setup_engine.registry import CANONICAL_SETUP_REGISTRY, build_tradeable_patterns
from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.patterns.pattern_inputs import build_authoritative_pattern_inputs

NOW = datetime(2026, 12, 22, 16, 0, tzinfo=timezone.utc)


def inputs(formation=()):
    frames = {}
    for name, seconds in (("10s", 10), ("1m", 60), ("5m", 300)):
        rows = [(10, 10, 10, 10)] * 40
        if name == "1m" and formation:
            rows[-len(formation):] = formation
        frames[name] = [
            Candle(*prices, 1000, NOW - timedelta(seconds=seconds * (len(rows) - i)))
            for i, prices in enumerate(rows)
        ]
    return build_authoritative_pattern_inputs(symbol="TEST", session_label="RTH_MID",
                                               timeframe_candles=frames, now=NOW)


@pytest.mark.parametrize("family", sorted(CANONICAL_SETUP_REGISTRY))
def test_flat_market_cannot_create_directional_entry(family):
    detector, = build_tradeable_patterns([family])
    result = detector.evaluate(inputs())
    assert not (result.detected and result.signal_class == "ENTRY"), family


def test_gap_alias_does_not_multiply_entries():
    detector, = build_tradeable_patterns(["GAP_GO", "GAP_CONTINUATION"])
    assert detector.canonical_setup_id == "GAP_GO"
    assert set(detector.requested_setup_ids) == {"GAP_GO", "GAP_CONTINUATION"}


GEOMETRY = {
    "RANGE_BREAK": [(9.9, 10., 9.8, 9.95)] * 6,
    "ASCENDING_TRIANGLE": [(9.95, 10., low, 9.96)
                           for low in (9.9, 9.7, 9.9, 9.76, 9.91, 9.82, 9.94)],
    "PENNANT": [(9.4, 9.65, 9.35, 9.6), (9.6, 9.85, 9.5, 9.8), (9.8, 10., 9.75, 9.99)]
               + [(9.8, 9.99-i*.02, 9.61+i*.02, 9.81) for i in range(5)],
}


@pytest.mark.parametrize("family", sorted(GEOMETRY))
def test_structure_requires_complete_window(family):
    detector, = build_tradeable_patterns([family])
    data = inputs(GEOMETRY[family])
    result = detector.evaluate(data)
    assert result.detected, result.rejection_reason
    assert result.trigger_level > result.stop_level > 0
    broken = replace(data, candles=data.candles[:-2] + data.candles[-1:])
    assert not detector.evaluate(broken).detected


@pytest.mark.parametrize("family", ["GAP_GO", "GAP_CONTINUATION", "PREMARKET_HIGH_BREAK"])
def test_supplied_premarket_reference_and_spread(family):
    from src.strategies.ross_momentum.patterns.pattern_inputs import LiquidityContext
    detector, = build_tradeable_patterns([family])
    base = inputs([(10., 10.25, 9.99, 10.2)])
    data = replace(base, levels=replace(base.levels, prior_close=8., premarket_high=10.1,
                   premarket_reference={"status": "COMPLETE_PRE", "high": 10.1}),
                   news_context={"trend_up": True},
                   liquidity_context=LiquidityContext(spread=.01, rvol=6., float_millions=3.))
    result = detector.evaluate(data)
    assert result.detected, result.rejection_reason
    wide = replace(data, liquidity_context=replace(data.liquidity_context, spread=.2))
    assert not detector.evaluate(wide).detected


@pytest.mark.parametrize("family", ["EMA_PULLBACK", "VWAP_PULLBACK", "TREND_CONTINUATION_STAIR_STEP"])
def test_liquidity_context_required_for_continuation(family):
    from src.strategies.ross_momentum.patterns.pattern_inputs import LiquidityContext
    detector, = build_tradeable_patterns([family])
    base = inputs([(10.,10.35,9.95,10.3), (10.3,10.6,10.2,10.55),
                   (10.55,10.9,10.45,10.85), (10.85,11.,10.65,10.97),
                   (10.94,10.95,10.74,10.76), (10.76,11.04,10.75,11.02)])
    candles = list(base.candles)
    candles[-2] = replace(candles[-2], volume=200)
    data = replace(base, candles=candles, timeframe_candles={**base.timeframe_candles,"1m":candles},
                   indicators=replace(base.indicators, ema9=10.8, ema20=10.6, vwap=10.78),
                   liquidity_context=LiquidityContext(spread=.01, rvol=6., float_millions=3.))
    result = detector.evaluate(data)
    assert result.detected, result.rejection_reason
    assert not detector.evaluate(replace(data, liquidity_context=LiquidityContext(spread=None))).detected
