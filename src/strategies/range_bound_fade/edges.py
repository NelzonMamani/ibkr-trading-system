"""Fade a previously tested fixed range towards its midpoint."""

from statistics import median

from src.strategies.support_resistance_channel.boundary import BOUNDARY_METHODS, detect_boundary


LEGACY_REACTIONS = {"BREAKDOWN_BODY_RECOVERY_VOLUME", "ALTERNATING_RAIL_ROTATION", "DISLOCATION_TO_PREPROBE_VWAP"}


EDGE_METHODS = {
    **dict.fromkeys(LEGACY_REACTIONS, 2),
    **BOUNDARY_METHODS,
    "CLIMACTIC_EDGE_REVERSAL": 4,
    "HIGH_EFFORT_STALLED_EDGE": 3,
}


EDGE_FAMILIES = {
    "BREAKDOWN_BODY_RECOVERY_VOLUME": "SF_RANGE_FAILURE",
    "ALTERNATING_RAIL_ROTATION": "SF_RANGE_BOUND_FADE",
    "DISLOCATION_TO_PREPROBE_VWAP": "SF_VWAP_FADE",
    "BOUNDARY_REJECTION": "SF_BOX_RANGE",
    "WICK_SWEEP_RECLAIM": "SF_KEY_LEVEL_RECLAIM",
    "FAILED_CLOSE_REENTRY": "SF_RANGE_FAILURE",
    "LOW_VOLUME_SWEEP_RETEST": "SF_KEY_LEVEL_RECLAIM",
    "DOUBLE_TEST_HOLD": "SF_RANGE_BOUND_FADE",
    "BOUNDARY_VWAP_RECLAIM": "SF_VWAP_FADE",
    "CLIMACTIC_EDGE_REVERSAL": "SF_RANGE_BOUND_FADE",
    "HIGH_EFFORT_STALLED_EDGE": "SF_RANGE_BOUND_FADE",
}


def _additional_setup(method, side, bars, rails, formation):
    if len(formation) < 5:
        return None
    ordinary = detect_boundary("BOUNDARY_REJECTION", side, bars, rails)
    swept = detect_boundary("WICK_SWEEP_RECLAIM", side, bars, rails)
    levels = swept or ordinary
    if levels is None:
        return None
    sign = 1 if side == "LONG" else -1
    edge = rails[-1][0] if sign == 1 else -rails[-1][1]
    near = lambda b: b.low if sign == 1 else -b.high
    width = rails[-1][1] - rails[-1][0]
    typical_volume = median(b.volume for b in formation)
    typical_range = median(b.high - b.low for b in formation)
    if typical_range <= 0 or typical_volume <= 0:
        return None
    probe = bars[-2]
    if method == "CLIMACTIC_EDGE_REVERSAL":
        first, second = bars[-4:-2]
        if not (sign * first.close > sign * second.close >= sign * probe.open
                and near(first) > near(second) > near(probe)
                and probe.volume >= 2 * typical_volume
                and probe.high - probe.low >= 1.5 * typical_range
                and sign * probe.close >= near(probe) + .65 * (probe.high - probe.low)):
            return None
    else:
        first = bars[-3]
        if not (edge <= near(first) <= edge + .10 * width
                and sign * first.close > edge
                and abs(near(first) - near(probe)) <= .05 * width
                and probe.high - probe.low <= typical_range
                and probe.volume >= 2 * typical_volume
                and probe.volume > first.volume):
            return None
        # Both tests define the structural risk, including the first extreme.
        stop = sign * min(near(first), near(probe))
        if sign * stop >= near(bars[-1]):
            return None
        levels = levels[0], stop, levels[2]
    return levels


def _legacy_reaction(method, side, bars, rails, formation):
    if not formation:
        return None
    sign = 1 if side == "LONG" else -1
    lower, upper = rails[-1]
    near, far = (lower, upper) if sign == 1 else (-upper, -lower)
    probe, last = bars[-2:]
    stop = probe.low if sign == 1 else -probe.high
    retest_low = last.low if sign == 1 else -last.high
    if not (stop < near and sign*probe.close <= near
            and stop < retest_low and near < sign*last.close < far
            and sign*last.open < sign*last.close):
        return None
    target = (near + far)/2
    trigger = near
    if method == "BREAKDOWN_BODY_RECOVERY_VOLUME":
        trigger = sign*probe.open
        if not (sign*probe.close < trigger < sign*last.close and probe.volume < last.volume):
            return None
    elif method == "ALTERNATING_RAIL_ROTATION":
        quarter = (far-near)/4
        visits = []
        for b in formation:
            value = sign*b.close
            visit = "near" if value <= near + quarter else "far" if value >= far-quarter else None
            if visit and (not visits or visits[-1] != visit):
                visits.append(visit)
        if len(visits) < 3 or "far" not in visits:
            return None
    else:
        preprobe = bars[:-2]
        volume = sum(b.volume for b in preprobe)
        if volume <= 0:
            return None
        target = sign*sum((b.high+b.low+b.close)*b.volume/3 for b in preprobe)/volume
        if target >= far or target-sign*probe.close < .01*abs(target):
            return None
    nearest_target = last.high if sign == 1 else -last.low
    if nearest_target >= target:
        return None
    return sign*trigger, sign*stop, sign*target


def detect_edge(method, side, bars, bounds, *, formation_length=None):
    if (method not in EDGE_METHODS or side not in ("LONG", "SHORT")
            or len(bars) != len(bounds) or len(bars) < EDGE_METHODS[method]
            or any(rail != bounds[-1] for rail in bounds)):
        return None
    if method in BOUNDARY_METHODS:
        levels = detect_boundary(method, side, bars, bounds)
    else:
        end = len(bars) - EDGE_METHODS[method]
        count = end if formation_length is None else formation_length
        if type(count) is not int or count < 0 or count > end:
            return None
        formation = bars[end-count:end]
        if method in LEGACY_REACTIONS:
            return _legacy_reaction(method, side, bars, bounds, formation)
        levels = _additional_setup(method, side, bars, bounds, formation)
    if levels is None:
        return None
    trigger, stop, _ = levels
    midpoint = sum(bounds[-1]) / 2
    sign = 1 if side == "LONG" else -1
    # The midpoint needs to remain ahead. A fill after reaching value is late.
    closest = bars[-1].high if side == "LONG" else -bars[-1].low
    return (trigger, stop, midpoint) if closest < sign * midpoint else None


def edge_trigger(method, side, bars, bounds, *, formation_length=None):
    """Select a governed trigger actually observed in this price sequence."""
    if detect_edge(method, side, bars, bounds, formation_length=formation_length) is None:
        return None
    sign = 1 if side == "LONG" else -1
    episode = bars[-EDGE_METHODS[method]:]
    edge = bounds[-1][0] if sign == 1 else -bounds[-1][1]
    near = lambda b: b.low if sign == 1 else -b.high
    swept = any(near(b) < edge for b in episode[:-1])
    if swept and method != "BOUNDARY_VWAP_RECLAIM":
        return "XL_LIQUIDITY_SWEEP_RECLAIM"
    history = bars[:-1]
    volume = sum(b.volume for b in history)
    vwap = sum(((b.high + b.low + b.close) / 3) * b.volume for b in history) / volume
    before, after = sign * history[-1].close, sign * bars[-1].close
    if before <= sign * vwap < after:
        return "XL_VWAP_RECLAIM"
    if len(history) >= 9:
        ema = sum(b.close for b in history[:9]) / 9
        for b in history[9:]:
            ema += .2 * (b.close - ema)
        if before <= sign * ema < after:
            return "XL_EMA_RECLAIM"
    return None
