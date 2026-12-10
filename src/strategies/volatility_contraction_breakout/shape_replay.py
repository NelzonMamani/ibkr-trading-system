"""Contraction structures measured on completed one-minute replay observations."""

from dataclasses import dataclass
from statistics import mean


@dataclass(frozen=True)
class Shape:
    name: str
    pivot: float
    stop: float


def measure_shape(kind, reference, formation, breakout):
    """Fixed six observations for boundaries; swing contractions can span more bars."""
    if len(formation) < 6 or min(b.volume for b in reference + formation) <= 0:
        return None
    if reference[-1].close <= reference[0].open:
        return None
    highs = [b.high for b in formation]
    lows = [b.low for b in formation]
    if kind == "progressive_vcp":
        # Each red downswing starts a pullback, followed by a green recovery.
        legs = []
        for bar in formation:
            if bar.close == bar.open:
                continue
            falling = bar.close < bar.open
            if not legs or falling != legs[-1][0]:
                legs.append((falling, []))
            legs[-1][1].append(bar)
        if len(legs) < 6 or [down for down, _ in legs] != [True, False] * (len(legs) // 2):
            return None
        pullbacks = [bars for down, bars in legs if down]
        floors = [min(b.low for b in bars) for bars in pullbacks]
        depths = [(bars[0].open - floor) / bars[0].open for bars, floor in zip(pullbacks, floors)]
        volume = [mean(b.volume for b in bars) for bars in pullbacks]
        if not (all(a > b > 0 for a,b in zip(depths, depths[1:]))
                and all(a < b for a,b in zip(floors, floors[1:]))
                and all(a > b for a,b in zip(volume, volume[1:]))):
            return None
        shape = Shape("Intraday progressive VCP pivot", max(highs), floors[-1])
    else:
        # Measure three two-bar boundary touches on each side.
        tops = [max(highs[i:i+2]) for i in range(0, 6, 2)]
        floors = [min(lows[i:i+2]) for i in range(0, 6, 2)]
        width = tops[0] - floors[0]
        if len(formation) != 6 or width <= 0 or not floors[0] < floors[1] < floors[2]:
            return None
        if kind == "ascending_triangle" and max(tops) - min(tops) <= width * 0.1:
            shape = Shape("Ascending triangle compression", max(tops), floors[-1])
        elif (kind == "pennant" and tops[0] > tops[1] > tops[2]
              and tops[0] - tops[2] > width * 0.1
              and reference[-1].close - reference[0].open >= width):
            shape = Shape("Bull pennant compression", tops[-1], floors[-1])
        else:
            return None
    if (breakout.close <= max(shape.pivot, breakout.open) or breakout.low <= shape.stop
            or breakout.volume < 1.5 * mean(b.volume for b in formation)
            or mean(b.volume for b in formation[-2:]) >= mean(b.volume for b in reference)):
        return None
    return shape
