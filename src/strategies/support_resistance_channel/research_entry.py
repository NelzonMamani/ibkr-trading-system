"""Evaluate and bind predeclared channel hypotheses to executable SIM quotes."""
from datetime import timedelta

from src.models.data_models import TradeIntent
from src.strategies.common.intraday_replay import (
    aware_time, contiguous_regular_bars, fresh_trigger_bar_end, positive_number, validate_replay_evidence,
)
from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection
from .boundary import BOUNDARY_METHODS, detect_boundary
from .breakout import BREAKOUT_METHODS, detect_breakout
from .channel_weakening import WEAKENING_METHODS, detect_weakening
from .geometry import GEOMETRY_METHODS, channel_bounds
from .strategy_policy_v2 import POLICY_V2


def _method_spec(method):
    if method in BOUNDARY_METHODS:
        family = "SF_BOX_RANGE" if method in {"BOUNDARY_REJECTION", "DOUBLE_TEST_HOLD"} else "SF_KEY_LEVEL_RECLAIM"
        return BOUNDARY_METHODS[method], detect_boundary, family
    if method in BREAKOUT_METHODS:
        family = "SF_RANGE_EXPANSION" if method == "EXPANDING_RANGE_BREAK" else "SF_KEY_LEVEL_BREAK"
        return BREAKOUT_METHODS[method], detect_breakout, family
    if method in WEAKENING_METHODS:
        return WEAKENING_METHODS[method], detect_weakening, "SF_KEY_LEVEL_BREAK"
    return None


def _observations(replay, quote, assessed_at, window):
    evidence = validate_replay_evidence(replay, quote, assessed_at=assessed_at,
                                        spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct)
    if evidence is None:
        return None
    bars = contiguous_regular_bars(replay.history, window.current_open)
    if not bars or any(bar.volume <= 0 for bar in bars):
        return None
    trigger_end = fresh_trigger_bar_end(bars[-1], evidence, assessed_at)
    return (bars, trigger_end) if trigger_end is not None else None


def discover_channel_entry(strategy, replay, quote, assessed_at, window):
    from .strategy import ChannelResearchCandidate
    observations = _observations(replay, quote, assessed_at, window)
    if observations is None:
        return None
    choices = []
    geometry_cache = {}
    for geometry in sorted(GEOMETRY_METHODS):
        for method in sorted((*BOUNDARY_METHODS, *BREAKOUT_METHODS, *WEAKENING_METHODS)):
            for side in ("LONG", "SHORT"):
                case = ChannelResearchCandidate(replay.candidate, replay.history, replay.target_r, replay.maximum_hold,
                                                geometry, method, side, replay.confluence)
                idea = _evaluate_case(strategy, case, quote, assessed_at, window, observations, geometry_cache)
                if idea is not None:
                    choices.append(idea)
    if not choices or len({idea.direction for idea in choices}) > 1:
        return None
    def key(idea):
        reward_risk = abs((idea.take_profit_price - idea.entry_price) / (idea.entry_price - idea.stop_loss_price))
        return -reward_risk, idea.decision_id
    selected = min(choices, key=key)
    selected.setup_metadata["qualifying_choices"] = tuple(
        (idea.setup_metadata["channel_geometry"], idea.setup_metadata["channel_method"]) for idea in choices
    )
    return selected


def measured_channel_entry(strategy, replay, quote, assessed_at, window):
    observations = _observations(replay, quote, assessed_at, window)
    if observations is None:
        return None
    return _evaluate_case(strategy, replay, quote, assessed_at, window, observations, {})


def _evaluate_case(strategy, replay, quote, assessed_at, window, observations, geometry_cache):
    if (replay.side not in ("LONG", "SHORT") or not isinstance(replay.method, str)
            or not isinstance(replay.geometry, str) or replay.geometry not in GEOMETRY_METHODS):
        return None
    spec = _method_spec(replay.method)
    if spec is None:
        return None
    bars, trigger_end = observations
    required, detector, family = spec
    formed = len(bars) - required
    if formed <= 0:
        return None
    cache_key = (replay.geometry, formed)
    if cache_key not in geometry_cache:
        geometry_cache[cache_key] = channel_bounds(replay.geometry, bars, formed)
    bounds = geometry_cache[cache_key]
    if bounds is None:
        return None
    levels = detector(replay.method, replay.side, bars, bounds)
    if levels is None or not all(positive_number(price) for price in levels):
        return None
    trigger, stop, target = levels
    long = replay.side == "LONG"
    entry = quote.ask if long else quote.bid
    if long:
        confirmed = quote.bid >= trigger and stop < entry < target
    else:
        confirmed = quote.ask <= trigger and target < entry < stop
    if not confirmed or abs(target - entry) / abs(entry - stop) < replay.target_r:
        return None
    extra = {}
    if replay.confluence is not None:
        from .confluence import verify_confluence
        extra = verify_confluence(replay.confluence, replay, bars, bounds, trigger, assessed_at)
        if extra is None:
            return None
        cross = extra.get("confluence_trigger_level")
        if cross is not None and (not positive_number(cross) or (quote.bid <= cross if long else quote.ask >= cross)):
            return None
        if extra.get("period") == "WEEK":
            family = "SF_WEEKLY_LEVEL_INTERACTION"
    trigger_id = "XL_RANGE_BREAK"
    if replay.method == "BOUNDARY_VWAP_RECLAIM":
        trigger_id = "XL_VWAP_RECLAIM"
    elif replay.method == "ABC_MEASURED_MOVE_CONTINUATION":
        trigger_id = "XL_MEASURED_MOVE"
    trigger_id = extra.get("confluence_trigger_id", trigger_id)
    row = replay.candidate
    lower, upper = bounds[-1]
    result = TradeIntent(
        symbol=row.symbol, direction=replay.side, strategy_name=strategy.name,
        confidence=1.0, rationale=f"Measured {replay.method} on {replay.geometry} channel.",
        synthetic=True, trader_type=strategy.trader_type, pattern_name=replay.method, rvol=row.rvol,
        setup_family_id=family, trigger_id=trigger_id,
        decision_id=f"P10:{row.con_id}:{trigger_end.isoformat()}:{replay.geometry}:{replay.method}:{replay.side}",
        stop_loss_price=stop, take_profit_price=target, invalidation_level=stop,
        setup_metadata={
            **extra, "con_id": row.con_id, "channel_method": replay.method, "channel_geometry": replay.geometry,
            "channel_branch": replay.method, "channel_support": lower, "channel_resistance": upper,
            "level_confirmation": "BREAKOUT_HIGH" if long else "BREAKDOWN_LOW",
            "channel_trigger": trigger, "channel_failure_level": trigger if detector is detect_breakout else None, "formation_start_utc": bars[0].timestamp.isoformat(),
            "formation_end_utc": bars[formed].timestamp.isoformat(), "trigger_completed_at_utc": trigger_end.isoformat(),
            "opening_cutoff_utc": window.current_close.isoformat(), "replay_minimum_target_r": replay.target_r,
            "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds(),
        },
    )
    result.entry_price = entry
    return result


def measured_channel_exit(intent, bar, assessed_at, filled_at):
    facts = intent.setup_metadata
    cutoff = aware_time(facts.get("opening_cutoff_utc"))
    assessed, filled, started = (aware_time(value) for value in (assessed_at, filled_at, bar.timestamp))
    failure = facts.get("channel_failure_level")
    hold = facts.get("replay_maximum_hold_seconds")
    stop, target = intent.stop_loss_price, intent.take_profit_price
    if (not intent.synthetic or intent.direction not in ("LONG", "SHORT") or cutoff is None
            or any(t is None for t in (started, assessed, filled)) or started < filled
            or started + timedelta(minutes=1) > assessed or not all(positive_number(v) for v in (stop, target, hold))
            or abcd_candle_rejection([bar], observed_at_utc=assessed, require_clock=True)):
        return None
    long = intent.direction == "LONG"
    if (long and bar.low <= stop) or (not long and bar.high >= stop):
        return "REPLAY_CHANNEL_STOP"
    if (long and bar.high >= target) or (not long and bar.low <= target):
        return "REPLAY_TARGET"
    if positive_number(failure) and (bar.close <= failure if long else bar.close >= failure):
        return "REPLAY_CHANNEL_CONFIRMATION_FAILED"
    if assessed >= cutoff:
        return "REPLAY_SESSION_CLOSE"
    if (assessed - filled).total_seconds() >= hold:
        return "REPLAY_TIME_STOP"
    return None
