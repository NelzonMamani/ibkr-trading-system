"""Measured long-only P12 research variants operating on scored, post-news bars."""
from src.setup_engine.setup_families.bull_flag import BullFlagPattern
from src.strategies.common.intraday_replay import (
    SIM_RECTANGLE_MEASUREMENT, confirmed_flag_break, confirmed_rectangle_break,
)


def measure_pattern(variant, *, bars, scored, symbol, spread, assessed_at, rectangle):
    """Return a frozen entry pivot and invalidation from completed bars, or no setup."""
    post = [bar for bar in bars if bar.timestamp >= scored]
    if len(post) < 3 or any(bar.volume <= 0 for bar in post):
        return None
    current = post[-1]
    if variant == "P12-S01":
        # The first shallow red bar follows an uninterrupted bullish advance.
        advance, pullback = post[:-2], post[-2]
        if (any(bar.close <= bar.open for bar in advance)
                or any(right.close <= left.close for left, right in zip(advance, advance[1:]))
                or pullback.close >= pullback.open or pullback.close >= advance[-1].close
                or pullback.volume >= advance[-1].volume
                or pullback.low <= (advance[0].open + advance[-1].close) / 2
                or current.volume <= pullback.volume or current.close <= pullback.high):
            return None
        return "First pullback", pullback.high, pullback.low

    if variant == "P12-S03":
        # Qualify the initial break, then observe an independent retest and release.
        if len(post) < SIM_RECTANGLE_MEASUREMENT.formation_bars + 3:
            return None
        retest = post[-2]
        breakout = confirmed_rectangle_break(
            rectangle, bars=post[:-2], symbol=symbol, spread=spread, assessed_at=retest.timestamp,
        )
        if breakout is None:
            return None
        pivot = breakout.trigger_level
        tolerance = breakout.setup_metadata["boundary_tolerance"]
        if (not pivot - tolerance <= retest.low <= pivot or retest.close <= pivot
                or current.close <= retest.high or current.volume <= retest.volume):
            return None
        return "Breakout retest", retest.high, retest.low

    if variant == "P12-S04":
        # Use the existing bull-flag detector on post-event data only.
        if len(post) < 9:
            return None
        flag = confirmed_flag_break(
            BullFlagPattern(), symbol=symbol, bars=post, formation=post[-6:-1],
            spread=spread, assessed_at=assessed_at,
        )
        if flag is None:
            return None
        return "News flag", flag.trigger_level, flag.stop_level

    if variant == "P12-S05":
        impulse, pause = post[-3:-1]
        # Three positive closes: body deceleration, then stronger range, body and participation.
        if (not impulse.open < impulse.close < pause.close < current.close
                or not 0 < pause.close - pause.open < impulse.close - impulse.open
                or pause.volume >= impulse.volume or current.volume <= pause.volume
                or current.close - current.open <= impulse.close - impulse.open
                or current.range <= impulse.range or current.close <= max(impulse.high, pause.high)):
            return None
        return "Momentum re-acceleration", max(impulse.high, pause.high), pause.low

    return None
