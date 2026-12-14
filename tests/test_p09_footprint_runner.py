from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.range_bound_fade.absorption import FootprintLevel, RangeFootprint
from src.strategies.range_bound_fade.strategy import RangeFadeResearchCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_range_bound_fade_replay import _dispatch, measured_fade


@pytest.fixture(params=["LONG", "SHORT"])
def footprint_setup(measured_fade, request):
    replay, _, quote, _ = measured_fade
    side = request.param
    start = replay.history.bars[0].timestamp
    formation = [Candle(11.5, 12, 11, c, 1000) for c in (11.4, 11.6) * 4]
    probe = Candle(11.09, 11.14, 10.96, 11.07, 1500)
    confirm = Candle(11.07, 11.19, 11.04, 11.18, 1100)
    levels = (FootprintLevel(10.96, 80, 820), FootprintLevel(11.07, 160, 140),
              FootprintLevel(11.14, 190, 110))
    all_bars = [*formation, probe, confirm]
    if side == "SHORT":
        all_bars = [Candle(23-b.open, 23-b.low, 23-b.high, 23-b.close, b.volume) for b in all_bars]
        levels = tuple(FootprintLevel(23-v.price, v.seller_initiated, v.buyer_initiated) for v in levels)
    bars = tuple(replace(b, timestamp=start+timedelta(minutes=i)) for i, b in enumerate(all_bars))
    now = start + timedelta(minutes=len(bars), seconds=2)
    receipt = RangeFootprint(replay.symbol, replay.candidate.con_id, "synthetic classified trades",
                             bars[-2].timestamp, bars[-1].timestamp, levels)
    history = replace(replay.history, bars=bars, request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    row = RangeFadeResearchCandidate(replay.candidate, history, 1.0, replay.maximum_hold,
                                     len(formation), "FOOTPRINT_ABSORPTION_FADE", side, footprint=receipt)
    last = bars[-1].close
    quote = replace(quote, last=last, bid=last-.005, ask=last+.005, asof_utc=now,
                    market_timestamp_utc=now-timedelta(seconds=1))
    return row, quote, now


def test_signed_edge_volume_drives_trade(footprint_setup):
    row, quote, now = footprint_setup
    intent, = _dispatch(StrategyRunner(), row, quote, now)
    assert intent.direction == row.side
    assert intent.take_profit_price == pytest.approx(11.5)


@pytest.mark.parametrize("fault", ["wrong_side", "incomplete", "late", "foreign", "wrong_minute", "missing"])
def test_absorption_requires_independent_matching_footprint(footprint_setup, fault):
    row, quote, now = footprint_setup
    f = row.footprint
    bad = {
        "wrong_side": replace(f, levels=tuple(FootprintLevel(v.price, v.seller_initiated, v.buyer_initiated)
                                              for v in f.levels)),
        "incomplete": replace(f, levels=f.levels[:-1]),
        "late": replace(f, received=now + timedelta(seconds=1)),
        "foreign": replace(f, con_id=f.con_id+1),
        "wrong_minute": replace(f, bar_start=f.bar_start-timedelta(minutes=1)),
        "missing": None,
    }[fault]
    assert _dispatch(StrategyRunner(), replace(row, footprint=bad), quote, now) == []


@pytest.mark.parametrize("distance", [-0.01, 0.0, 0.01])
def test_absorption_requires_untraded_midpoint_on_confirmation(footprint_setup, distance):
    row, quote, now = footprint_setup
    bars = row.history.bars
    extreme = {"high": 11.5 + distance} if row.side == "LONG" else {"low": 11.5 - distance}
    history = replace(row.history, bars=(*bars[:-1], replace(bars[-1], **extreme)))
    intents = _dispatch(StrategyRunner(), replace(row, history=history), quote, now)
    assert len(intents) == (1 if distance < 0 else 0)
