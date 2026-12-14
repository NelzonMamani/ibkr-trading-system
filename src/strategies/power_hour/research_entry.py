"""Discover close-relative trading hypotheses from observable receipts in SIM."""
from datetime import timedelta

from src.models.data_models import TradeIntent
from src.strategies.common.intraday_replay import (
    aware_time, contiguous_regular_bars, fresh_trigger_bar_end, positive_number, validate_replay_evidence,
)
from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection
from . import auction, levels, momentum, resumption, seasonality
from .strategy_policy_v2 import POLICY_V2


DETECTORS = {name: (family, trigger, module.detect)
             for module in (auction, levels, momentum, resumption, seasonality)
             for name, (family, trigger) in module.METHODS.items()}


def measured_entry(strategy, replay, quote, assessed, window, expiry, *, discover):
    evidence = validate_replay_evidence(replay, quote, assessed_at=assessed,
                                        spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct)
    if evidence is None or type(replay.baseline_bars) is not int or replay.baseline_bars < 3:
        return None
    bars = contiguous_regular_bars(replay.history, window.current_open)
    if (len(bars) <= replay.baseline_bars or any(b.volume <= 0 for b in bars)
            or bars[-1].timestamp < window.current_close - timedelta(hours=1)):
        return None
    duration = replay.history.request_spec.duration_str.split()
    if (len(duration) != 2 or not duration[0].isascii() or not duration[0].isdigit()
            or len(duration[0]) > 9 or int(duration[0]) <= 0 or duration[1] not in {"S", "D", "W", "M", "Y"}
            or (duration[1] == "S" and len(bars)*60 > int(duration[0]))):
        return None
    end = fresh_trigger_bar_end(bars[-1], evidence, assessed)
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
            signal = detector(method, side, bars, replay, assessed)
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
                ratio = abs(target-entry) / abs(entry-stop)
                if ratio >= replay.target_r:
                    choices.append((ratio, method, side, family, trigger_id, trigger, stop, target, entry))
    if not choices or len({c[2] for c in choices}) > 1:
        return None
    choices.sort(key=lambda c: (-c[0], c[1]))
    _, method, side, family, trigger_id, trigger, stop, target, entry = choices[0]
    if trigger_id == "XL_HOD_BREAK" and side == "SHORT":
        family, trigger_id = "SF_KEY_LEVEL_BREAK", "XL_RANGE_BREAK"
    row = replay.candidate
    intent = TradeIntent(symbol=row.symbol, direction=side, strategy_name=strategy.name,
        confidence=1.0, synthetic=True, trader_type=strategy.trader_type, pattern_name=method, rvol=row.rvol,
        rationale=f"Final-hour {method} confirmed through {trigger:g}.",
        setup_family_id=family, trigger_id=trigger_id, stop_loss_price=stop,
        take_profit_price=target, invalidation_level=stop,
        decision_id=f"P07:{row.con_id}:{end.isoformat()}:{side}:{method}",
        setup_metadata={"con_id": row.con_id, "power_hour_method": method, "power_hour_trigger": trigger,
                        "entry_assessed_at_utc": assessed.isoformat(),
                        "qualifying_choices": tuple(c[1] for c in choices), "trigger_completed_at_utc": end.isoformat(),
                        "opening_cutoff_utc": window.current_close.isoformat(), "session_close_utc": window.current_close.isoformat(),
                        "replay_entry_expires_at_utc": expiry.isoformat(), "replay_minimum_target_r": replay.target_r,
                        "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds()})
    intent.entry_price = entry
    return intent


def measured_exit(intent, bar, assessed_at, filled_at):
    meta = intent.setup_metadata
    assessed, filled, started, cutoff = (aware_time(x) for x in
        (assessed_at, filled_at, bar.timestamp, meta.get("session_close_utc")))
    long = intent.direction == "LONG"
    stop, target, trigger = intent.stop_loss_price, intent.take_profit_price, meta.get("power_hour_trigger")
    hold = meta.get("replay_maximum_hold_seconds")
    if (intent.synthetic is not True or intent.direction not in ("LONG", "SHORT")
            or None in (assessed, filled, started, cutoff) or started < filled
            or started + timedelta(minutes=1) > assessed or not all(positive_number(v) for v in (stop,target,trigger,hold))
            or abcd_candle_rejection([bar], observed_at_utc=assessed, require_clock=True)):
        return None
    if (long and bar.low <= stop) or (not long and bar.high >= stop):
        return "REPLAY_POWER_HOUR_STOP"
    if (long and bar.high >= target) or (not long and bar.low <= target):
        return "REPLAY_TARGET"
    if assessed >= cutoff:
        return "REPLAY_SESSION_CLOSE"
    if (assessed-filled).total_seconds() >= hold:
        return "REPLAY_TIME_STOP"
    if (long and bar.close < trigger) or (not long and bar.close > trigger):
        return "REPLAY_POWER_HOUR_FAILURE"
    return None
