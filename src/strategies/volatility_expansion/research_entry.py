"""Discover expansions from dated, observable evidence in the regular-session replay."""

from datetime import timedelta

from src.models.data_models import TradeIntent
from src.strategies.common.intraday_replay import (
    aware_time, contiguous_regular_bars, fresh_trigger_bar_end, positive_number, validate_replay_evidence,
)
from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection
from . import compression, flags, impulse, levels, realized
from .strategy_policy_v2 import POLICY_V2


DETECTORS = {
    method: (family, trigger, module.detect)
    for module in (compression, flags, impulse, levels, realized)
    for method, (family, trigger) in module.METHODS.items()
}


def measured_expansion_entry(strategy, replay, quote, assessed_at, window, *, discover):
    evidence = validate_replay_evidence(replay, quote, assessed_at=assessed_at,
                                        spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct)
    if evidence is None or type(replay.baseline_bars) is not int or replay.baseline_bars < 3:
        return None
    bars = contiguous_regular_bars(replay.history, window.current_open)
    if len(bars) <= replay.baseline_bars or any(bar.volume <= 0 for bar in bars):
        return None
    duration = replay.history.request_spec.duration_str.split()
    if (len(duration) != 2 or not duration[0].isascii() or not duration[0].isdigit()
            or len(duration[0]) > 9 or int(duration[0]) <= 0 or duration[1] not in {"S", "D", "W", "M", "Y"}
            or (duration[1] == "S" and len(bars) * 60 > int(duration[0]))):
        return None
    end = fresh_trigger_bar_end(bars[-1], evidence, assessed_at)
    if end is None:
        return None
    if discover:
        methods, sides = sorted(DETECTORS), ("LONG", "SHORT")
    elif isinstance(replay.method, str) and replay.method in DETECTORS and replay.side in ("LONG", "SHORT"):
        methods, sides = (replay.method,), (replay.side,)
    else:
        return None
    choices = []
    for method in methods:
        family, trigger_id, detector = DETECTORS[method]
        for side in sides:
            signal = detector(method, side, bars, replay, assessed_at)
            if signal is None or not all(positive_number(v) for v in signal):
                continue
            trigger, stop, target = signal
            long = side == "LONG"
            entry = quote.ask if long else quote.bid
            if long:
                confirmed = quote.bid >= trigger and stop < entry < target
            else:
                confirmed = quote.ask <= trigger and target < entry < stop
            if confirmed:
                ratio = abs(target - entry) / abs(entry - stop)
                if ratio >= replay.target_r:
                    choices.append((ratio, method, side, family, trigger_id, trigger, stop, target, entry))
    if not choices or len({choice[2] for choice in choices}) > 1:
        return None
    choices.sort(key=lambda c: (-c[0], c[1]))
    ratio, method, side, family, trigger_id, trigger, stop, target, entry = choices[0]
    row = replay.candidate
    intent = TradeIntent(
        symbol=row.symbol, direction=side, strategy_name=strategy.name, confidence=1.0,
        rationale=f"Observed {method} with directional expansion through {trigger:g}.",
        trader_type=strategy.trader_type, synthetic=True, rvol=row.rvol, pattern_name=method,
        setup_family_id=family, trigger_id=trigger_id, stop_loss_price=stop,
        take_profit_price=target, invalidation_level=stop,
        decision_id=f"P08:{row.con_id}:{end.isoformat()}:{side}:{method}",
        setup_metadata={"con_id": row.con_id, "expansion_method": method, "expansion_trigger": trigger,
                        "qualifying_choices": tuple(choice[1] for choice in choices),
                        "trigger_completed_at_utc": end.isoformat(), "opening_cutoff_utc": window.current_close.isoformat(),
                        "replay_minimum_target_r": replay.target_r, "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds()},
    )
    intent.entry_price = entry
    return intent


def expansion_exit(intent, bar, assessed_at, filled_at):
    meta = intent.setup_metadata
    assessed, filled, started, cutoff = (aware_time(x) for x in
        (assessed_at, filled_at, bar.timestamp, meta.get("opening_cutoff_utc")))
    long = intent.direction == "LONG"
    stop, target = intent.stop_loss_price, intent.take_profit_price
    trigger, hold = meta.get("expansion_trigger"), meta.get("replay_maximum_hold_seconds")
    if (intent.synthetic is not True or intent.direction not in ("LONG", "SHORT")
            or None in (assessed, filled, started, cutoff) or started < filled
            or started + timedelta(minutes=1) > assessed or not all(positive_number(v) for v in (stop,target,trigger,hold))
            or abcd_candle_rejection([bar], observed_at_utc=assessed, require_clock=True)):
        return None
    if (long and bar.low <= stop) or (not long and bar.high >= stop):
        return "REPLAY_EXPANSION_STOP"
    if (long and bar.high >= target) or (not long and bar.low <= target):
        return "REPLAY_TARGET"
    if (long and bar.close < trigger) or (not long and bar.close > trigger):
        return "REPLAY_EXPANSION_FAILURE"
    if assessed >= cutoff:
        return "REPLAY_SESSION_CLOSE"
    if (assessed-filled).total_seconds() >= hold:
        return "REPLAY_TIME_STOP"
    return None
