"""Measure range-fade choices before issuing a bounded synthetic entry."""
from datetime import timedelta

from src.models.data_models import TradeIntent
from src.strategies.common.intraday_replay import (
    aware_time, contiguous_regular_bars, fresh_trigger_bar_end, positive_number, validate_replay_evidence,
)
from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection
from .absorption import ABSORPTION_METHODS, detect_absorption
from .edges import EDGE_FAMILIES, EDGE_METHODS, detect_edge
from .regime import measure_range
from .session_level_fades import SESSION_METHODS, detect_session
from .strategy_policy_v2 import POLICY_V2
from .value import VALUE_FAMILIES, VALUE_METHODS, VALUE_TRIGGERS, RangeVolumeProfile, detect_value


_METHODS = {**EDGE_METHODS, **VALUE_METHODS, **SESSION_METHODS, **ABSORPTION_METHODS}


def _evaluate(method, side, bars, bounds, replay, now):
    if method in EDGE_METHODS:
        from .edges import edge_trigger
        levels = detect_edge(method, side, bars, bounds, formation_length=replay.baseline_bars)
        trigger = edge_trigger(method, side, bars, bounds, formation_length=replay.baseline_bars) if levels else None
        return levels, EDGE_FAMILIES[method], trigger
    if method in VALUE_METHODS:
        profile = replay.profile
        if method.startswith("PROFILE_") and (
                not isinstance(profile, RangeVolumeProfile) or profile.symbol != replay.symbol
                or type(profile.con_id) is not int or profile.con_id != replay.candidate.con_id):
            return None, None, None
        levels = detect_value(method, side, bars, bounds, profile)
        return levels, VALUE_FAMILIES[method], VALUE_TRIGGERS[method]
    if method in SESSION_METHODS:
        levels = detect_session(method, side, bars, bounds, replay, now)
    else:
        levels = detect_absorption(method, side, bars, bounds, replay, now)
    return levels, "SF_KEY_LEVEL_RECLAIM", "XL_LIQUIDITY_SWEEP_RECLAIM"


def measured_fade_entry(strategy, replay, quote, assessed_at, window, *, discover):
    evidence = validate_replay_evidence(replay, quote, assessed_at=assessed_at,
                                        spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct)
    if evidence is None or type(replay.baseline_bars) is not int or replay.baseline_bars < 6:
        return None
    bars = contiguous_regular_bars(replay.history, window.current_open)
    if not bars or any(b.volume <= 0 for b in bars):
        return None
    # Intraday IBKR duration in seconds must cover the observed complete bars.
    duration = replay.history.request_spec.duration_str.split()
    if len(duration) != 2 or not duration[0].isascii() or not duration[0].isdigit() or len(duration[0]) > 9:
        return None
    periods = int(duration[0])
    if (periods < 1 or duration[1] not in {"S", "D", "W", "M", "Y"}
            or (duration[1] == "S" and len(bars) * 60 > periods)):
        return None
    trigger_end = fresh_trigger_bar_end(bars[-1], evidence, assessed_at)
    if trigger_end is None:
        return None
    if discover:
        methods, sides = sorted(_METHODS), ("LONG", "SHORT")
    elif isinstance(replay.method, str) and replay.method in _METHODS and replay.side in ("LONG", "SHORT"):
        methods, sides = (replay.method,), (replay.side,)
    else:
        return None

    cache, choices = {}, []
    for method in methods:
        count = _METHODS[method]
        end = len(bars) - count
        begin = end - replay.baseline_bars
        if begin < 0:
            continue
        if count not in cache:
            cache[count] = measure_range(bars[begin:end])
        rails = cache[count]
        if rails is None:
            continue
        bounds = [rails] * len(bars)
        for side in sides:
            levels, family, trigger_id = _evaluate(method, side, bars, bounds, replay, assessed_at)
            if levels is None or not trigger_id or not all(positive_number(v) for v in levels):
                continue
            trigger, stop, target = levels
            long = side == "LONG"
            entry = quote.ask if long else quote.bid
            if long:
                confirmed = stop < entry < target and quote.bid >= trigger
            else:
                confirmed = target < entry < stop and quote.ask <= trigger
            if not confirmed:
                continue
            ratio = abs((target-entry)/(entry-stop))
            if ratio >= replay.target_r:
                choices.append((ratio, method, side, family, trigger_id, trigger, stop, target, entry, rails, begin, end))
    if not choices or len({choice[2] for choice in choices}) > 1:
        return None
    choices.sort(key=lambda c: (-c[0], c[1]))
    _, method, side, family, trigger_id, trigger, stop, target, entry, rails, begin, end = choices[0]
    row = replay.candidate
    intent = TradeIntent(
        symbol=row.symbol, direction=side, strategy_name=strategy.name, confidence=1.0, synthetic=True,
        rationale=f"Balanced range and confirmed {method} towards {target:g}.",
        pattern_name=method, trader_type=strategy.trader_type, rvol=row.rvol,
        setup_family_id=family, trigger_id=trigger_id, stop_loss_price=stop,
        take_profit_price=target, invalidation_level=stop,
        decision_id=f"P09:{row.con_id}:{trigger_end.isoformat()}:{side}:{method}",
        setup_metadata={"con_id": row.con_id, "range_method": method, "range_branch": method,
                        "box_setup_family_id": "SF_BOX_RANGE", "range_lower": rails[0], "range_upper": rails[1],
                        "range_midpoint": sum(rails)/2, "range_trigger": trigger,
                        "qualifying_choices": tuple(c[1] for c in choices),
                        "baseline_start_utc": bars[begin].timestamp.isoformat(),
                        "baseline_end_utc": bars[end].timestamp.isoformat(),
                        "trigger_completed_at_utc": trigger_end.isoformat(),
                        "opening_cutoff_utc": window.current_close.isoformat(),
                        "replay_minimum_target_r": replay.target_r,
                        "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds()},
    )
    intent.entry_price = entry
    return intent


def measured_fade_exit(intent, bar, assessed_at, filled_at):
    meta = intent.setup_metadata
    assessed, filled, started, cutoff = (aware_time(x) for x in
        (assessed_at, filled_at, bar.timestamp, meta.get("opening_cutoff_utc")))
    long = intent.direction == "LONG"
    stop, target = intent.stop_loss_price, intent.take_profit_price
    rail = meta.get("range_lower" if long else "range_upper")
    hold = meta.get("replay_maximum_hold_seconds")
    if (intent.synthetic is not True or intent.direction not in ("LONG", "SHORT")
            or None in (assessed, filled, started, cutoff) or started < filled
            or started + timedelta(minutes=1) > assessed or not all(positive_number(v) for v in (stop,target,rail,hold))
            or abcd_candle_rejection([bar], observed_at_utc=assessed, require_clock=True)):
        return None
    if (long and bar.low <= stop) or (not long and bar.high >= stop):
        return "REPLAY_RANGE_STOP"
    if (long and bar.high >= target) or (not long and bar.low <= target):
        return "REPLAY_TARGET"
    if (long and bar.close < rail) or (not long and bar.close > rail):
        return "REPLAY_RANGE_RECLAIM_FAILED"
    if assessed >= cutoff:
        return "REPLAY_SESSION_CLOSE"
    if (assessed-filled).total_seconds() >= hold:
        return "REPLAY_TIME_STOP"
    return None
