from dataclasses import dataclass, replace

import pytest

from src.strategies.trend_following_classic.breakout_signals import (
    METHODS, breakout_signal, detect,
)


@dataclass(frozen=True)
class Bar:
    open: float
    high: float
    low: float
    close: float


def bar(close, width=1.):
    return Bar(close, close+width, close-width, close)


def inverse(rows):
    return [Bar(250-b.open, 250-b.low, 250-b.high, 250-b.close) for b in rows]


@pytest.mark.parametrize("method", sorted(METHODS - {"TURTLE_S1_20", "TURTLE_S1_FAILSAFE_55"}))
def test_unique_entry_both_directions(method):
    if method in {"PARABOLIC_SAR_FLIP", "SUPERTREND_FLIP"}:
        # Force a known preceding trend, including for the short mirror.
        history = [bar(float(140+i)) for i in range(14)]
        history.extend(bar(float(150-i)) for i in range(40))
        history.append(bar(125.))
    else:
        length = 254 if method == "DONCHIAN_252" else 61
        history = [bar(100. + .1 * (i % 2)) for i in range(length)] + [bar(106.)]
    long = breakout_signal(method, history)
    short = breakout_signal(method, inverse(history))
    assert long and long.direction == "LONG" and long.stop_level < long.trigger_level
    assert short and short.direction == "SHORT" and short.stop_level > short.trigger_level
    assert detect(method, history) and not detect(method, inverse(history))


def test_turtle_requires_completed_previous_breakout_and_replays_its_loss():
    rows = [bar(100.)] * 60 + [bar(103.)]
    assert not detect("TURTLE_S1_20", rows)
    # A gap down exits the first shadow at a loss. Next breakout is eligible.
    rows += [bar(98.), bar(106.)]
    assert detect("TURTLE_S1_20", rows)
    assert breakout_signal("TURTLE_S1_20", inverse(rows)).direction == "SHORT"
    assert not detect("TURTLE_S1_FAILSAFE_55", rows)


def test_turtle_prior_win_skips_fast_entry_enables_55_day_failsafe():
    rows = [bar(100.)] * 60 + [bar(float(x)) for x in range(103,125)]
    rows += [bar(113.), bar(128.)]
    assert not detect("TURTLE_S1_20", rows)
    assert detect("TURTLE_S1_FAILSAFE_55", rows)
    assert detect("TURTLE_S2_55", rows)


def test_reject_ambiguous_turtle_bar_insufficient_or_malformed_history():
    rows = [bar(100.)] * 60
    assert not detect("TURTLE_S2_55", rows + [Bar(100, 120, 80, 115)])
    for name in METHODS:
        assert not detect(name, [bar(100.)] * 2)
        assert not detect(name, rows + [Bar(120, 115, 116, 121)])
        assert not detect(name, rows + [bar(float("nan"))])


@pytest.mark.parametrize("field", ("open", "high", "low", "close"))
def test_breakout_refuses_unrepresentable_ohlc(field):
    rows = [bar(100. + .1 * (i % 2)) for i in range(61)] + [bar(106.)]
    signal = breakout_signal("DONCHIAN_20", rows)
    assert signal is not None
    assert (signal.direction, signal.trigger_level, signal.stop_level) == ("LONG", 101.1, 99.0)

    malformed = [*rows[:-1], replace(rows[-1], **{field: 10**400})]
    assert breakout_signal("DONCHIAN_20", malformed) is None
