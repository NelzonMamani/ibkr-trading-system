from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.patterns.pattern_orb import _ORB_RANGE_LOCK, detect_orb
from src.strategies.common.triggers.trigger_orb import evaluate_orb_trigger
from src.strategies.ross_momentum.patterns.pattern_inputs import IndicatorSet, LevelSet, LiquidityContext, PatternInputs
from src.strategies.ross_momentum_strategy_v1 import RossMomentumStrategyV1
from src.strategies.strategy_contracts import SessionContext


def _candles(rows: list[tuple[float, float, float, float, float]]) -> list[Candle]:
    start = datetime(2026, 3, 30, 14, 30, tzinfo=timezone.utc)
    out: list[Candle] = []
    for idx, (o, h, l, c, v) in enumerate(rows):
        out.append(Candle(open=o, high=h, low=l, close=c, volume=v, timestamp=start + timedelta(minutes=idx)))
    return out


def _base_inputs() -> PatternInputs:
    return PatternInputs(
        symbol="ORB",
        timeframe="1m",
        session_context=SessionContext.REGULAR,
        candles=_candles(
            [
                (10.00, 10.12, 9.95, 10.05, 1000),
                (10.05, 10.15, 10.00, 10.11, 1100),
                (10.11, 10.20, 10.05, 10.17, 1200),
                (10.17, 10.25, 10.10, 10.20, 1300),
                (10.20, 10.30, 10.12, 10.23, 1400),
                (10.23, 10.45, 10.22, 10.42, 2200),
            ]
        ),
        levels=LevelSet(
            premarket_high=10.45,
            premarket_low=9.80,
            hod=10.30,
            lod=9.95,
            key_levels={"OPENING_RANGE_HIGH": 10.30, "OPENING_RANGE_LOW": 9.95},
        ),
        indicators=IndicatorSet(ema9=10.28, ema20=10.18, vwap=10.24),
        liquidity_context=LiquidityContext(spread=0.003, rvol=2.1, float_millions=18.0),
        news_context={"session_phase": "MORNING", "macd": 0.25, "last_pullback_low": 10.12},
    )


def test_valid_breakout_detected() -> None:
    _ORB_RANGE_LOCK.clear()
    result = detect_orb(_base_inputs())
    assert result.detected is True
    assert result.setup_id == "P_ORB"
    assert result.trigger_level == 10.30
    assert result.stop_level == 9.95
    assert result.invalidation_level == 9.95
    assert result.target_suggestion == "Continuation above the completed opening-range high."


def test_orb_objective_does_not_waive_missing_target_contract() -> None:
    from src.strategies.ross_momentum.decision_policy import validate_entry_contract
    _ORB_RANGE_LOCK.clear()
    result = detect_orb(_base_inputs())
    assert validate_entry_contract(result) == (True, "ok")
    for missing in (None, "", " "):
        assert validate_entry_contract(replace(result, target_suggestion=missing)) == (False, "missing_target")
    rejected = detect_orb(replace(_base_inputs(), candles=[]))
    assert not rejected.detected and rejected.target_suggestion is None


def test_no_break_rejected() -> None:
    inputs = _base_inputs()
    rows = [(c.open, c.high, c.low, c.close, c.volume) for c in inputs.candles]
    rows[-1] = (10.23, 10.29, 10.19, 10.26, 2200)
    result = detect_orb(replace(inputs, candles=_candles(rows)))
    assert result.detected is False
    assert result.rejection_reason == "no_break_above_orh"


def test_no_hold_rejected() -> None:
    inputs = _base_inputs()
    rows = [(c.open, c.high, c.low, c.close, c.volume) for c in inputs.candles]
    rows[-1] = (10.23, 10.55, 10.18, 10.29, 2200)
    result = detect_orb(replace(inputs, candles=_candles(rows)))
    assert result.detected is False
    assert result.rejection_reason == "no_hold_above_orh"


def test_low_volume_rejected() -> None:
    inputs = _base_inputs()
    rows = [(c.open, c.high, c.low, c.close, c.volume) for c in inputs.candles]
    rows[-1] = (10.23, 10.45, 10.22, 10.42, 900)
    result = detect_orb(replace(inputs, candles=_candles(rows)))
    assert result.detected is False
    assert result.rejection_reason == "breakout_volume_below_opening_average"


def test_below_vwap_rejected() -> None:
    inputs = _base_inputs()
    result = detect_orb(replace(inputs, indicators=IndicatorSet(ema9=10.28, ema20=10.18, vwap=10.52)))
    assert result.detected is False
    assert result.rejection_reason == "price_below_vwap"


def test_orb_trigger_fires_correctly() -> None:
    inputs = _base_inputs()
    trigger = evaluate_orb_trigger(
        {"setup_family_id": "OPENING_RANGE_BREAKOUT", "trigger_level": 10.30},
        {
            "candles": inputs.candles,
        },
    )
    assert trigger["trigger_ready_now"] is True
    assert trigger["trigger_type"] == "XL_ORB_BREAK"
    assert trigger["trigger_state"] == "FIRED"


@pytest.mark.parametrize(("timeframe", "bar_seconds"), [("10s", 10), ("1m", 60)])
@pytest.mark.parametrize(("previous_close", "current_low", "gap", "forming", "expected"), [
    (10.39, 10.30, 0, False, "XL_ORB_RETEST"),
    (10.30, 10.30, 0, False, "XL_ORB_BREAK"),
    (10.39, 10.31, 0, False, "XL_ORB_BREAK"),
    (10.39, 10.30, 1, False, "XL_ORB_BREAK"),
    (10.39, 10.30, 0, True, "XL_ORB_BREAK"),
])
def test_orb_retest_classification_uses_completed_break_and_test(
        timeframe, bar_seconds, previous_close, current_low, gap, forming, expected):
    from src.core.engines.trigger_engine import TriggerEngine

    start = datetime(2026, 3, 30, 13, 35, tzinfo=timezone.utc)
    candles = [
        Candle(open=10.29, high=10.41, low=10.28, close=previous_close, volume=2000, timestamp=start),
        Candle(open=10.39, high=10.45, low=current_low, close=10.42, volume=2100,
               timestamp=start + timedelta(seconds=(1 + gap) * bar_seconds)),
    ]
    observed_at = candles[-1].timestamp + timedelta(seconds=bar_seconds - int(forming))
    trigger, = TriggerEngine().evaluate_triggers(
        symbol="ORB", candles=candles, levels={}, structure={},
        setups=[{
            "setup_family_id": "OPENING_RANGE_BREAKOUT", "trigger_level": 10.30,
            "stop_level": 10.10, "invalidation_level": 10.10, "source": "canonical_pattern_result",
            "execution_stream": {"observed_at_utc": observed_at.isoformat(),
                                 "execution_trigger_timeframe": timeframe, "stream_provenance": "PRESENT"},
        }],
    )
    assert trigger["trigger_ready_now"]
    assert trigger["trigger_type"] == expected
    assert trigger["trigger_price_reference"] == 10.30
    assert trigger["stop_price_reference"] == 10.10


def test_orb_trigger_armed_uses_pattern_trigger_level_only() -> None:
    inputs = _base_inputs()
    rows = [(c.open, c.high, c.low, c.close, c.volume) for c in inputs.candles]
    rows[-1] = (10.23, 10.30, 10.22, 10.29, 2200)
    candles = _candles(rows)
    trigger = evaluate_orb_trigger(
        {"setup_family_id": "OPENING_RANGE_BREAKOUT", "trigger_level": 10.30},
        {
            "candles": candles,
            "active_breakout_range": {"upper": 10.10, "lower": 9.90},
            "key_levels": {"OPENING_RANGE_HIGH": 10.10},
        },
    )
    assert trigger["trigger_ready_now"] is False
    assert trigger["trigger_state"] == "ARMED"
    assert trigger["trigger_reason"] == "orb_trigger_armed"


def test_orb_trigger_blocked_when_missing_orh() -> None:
    inputs = _base_inputs()
    trigger = evaluate_orb_trigger(
        {"setup_family_id": "OPENING_RANGE_BREAKOUT"},
        {"candles": inputs.candles},
    )
    assert trigger["trigger_ready_now"] is False
    assert trigger["trigger_state"] == "BLOCKED"
    assert trigger["trigger_reason"] == "missing_orh"


def test_orb_range_lock_prevents_late_mutation() -> None:
    _ORB_RANGE_LOCK.clear()
    inputs = _base_inputs()
    opening = datetime(2026, 3, 30, 13, 30, tzinfo=timezone.utc)
    candles = [replace(bar, timestamp=opening + timedelta(minutes=index))
        for index, bar in enumerate(inputs.candles)]
    inputs = replace(inputs, candles=candles, levels=replace(inputs.levels, key_levels={}),
        observed_at_utc=opening + timedelta(minutes=6))
    first = detect_orb(inputs)
    assert first.detected is True
    candles[4] = replace(candles[4], high=11.50, low=9.50)
    second = detect_orb(inputs)
    assert second.detected is True
    assert second.trigger_level == first.trigger_level
    assert second.stop_level == first.stop_level


def test_orb_opening_range_lock_is_scoped_to_the_current_new_york_session():
    _ORB_RANGE_LOCK.clear()
    inputs = _base_inputs()
    opening = datetime(2026, 3, 30, 13, 30, tzinfo=timezone.utc)
    session = [replace(bar, timestamp=opening + timedelta(minutes=index))
        for index, bar in enumerate(inputs.candles)]
    inputs = replace(inputs, candles=session, levels=replace(inputs.levels, key_levels={}),
        observed_at_utc=opening + timedelta(minutes=6))
    assert detect_orb(inputs).detected
    next_opening = opening + timedelta(days=1)
    next_session = [replace(bar, timestamp=next_opening + timedelta(minutes=index),
        high=bar.high + .1, volume=5000)
        for index, bar in enumerate(session)]
    next_inputs = replace(inputs, candles=[*session, *next_session],
        observed_at_utc=next_opening + timedelta(minutes=6))
    result = detect_orb(next_inputs)
    assert not result.detected
    assert result.rejection_reason == "breakout_volume_below_opening_average"
    result = detect_orb(replace(next_inputs,
        candles=[*next_inputs.candles[:-1], replace(next_session[-1], volume=5100)]))
    assert result.detected
    assert result.trigger_level == pytest.approx(10.40)


def test_orb_opening_range_lock_is_scoped_to_the_verified_contract():
    _ORB_RANGE_LOCK.clear()
    inputs = _base_inputs()
    opening = datetime(2026, 3, 30, 13, 30, tzinfo=timezone.utc)
    candles = [replace(bar, timestamp=opening + timedelta(minutes=i))
               for i, bar in enumerate(inputs.candles)]
    levels = replace(inputs.levels, opening_range_candles=tuple(candles[:5]), opening_range_con_id=123)
    source = replace(inputs, candles=candles, levels=levels, observed_at_utc=opening + timedelta(minutes=6))
    assert detect_orb(source).trigger_level == pytest.approx(10.30)

    revised = [replace(bar, high=bar.high + .10) for bar in candles]
    revised_levels = replace(levels, opening_range_candles=tuple(revised[:5]))
    assert detect_orb(replace(source, candles=revised, levels=revised_levels)).trigger_level == pytest.approx(10.30)

    different_contract = replace(revised_levels, opening_range_con_id=789)
    result = detect_orb(replace(source, candles=revised, levels=different_contract))
    assert result.detected and result.trigger_level == pytest.approx(10.40)


def test_orb_requires_a_complete_current_day_opening_window():
    _ORB_RANGE_LOCK.clear()
    inputs = _base_inputs()
    opening = datetime(2026, 3, 30, 13, 30, tzinfo=timezone.utc)
    session = [replace(bar, timestamp=opening + timedelta(minutes=index))
        for index, bar in enumerate(inputs.candles)]
    prior = replace(session[0], timestamp=opening - timedelta(days=3))
    result = detect_orb(replace(inputs, candles=[prior, *session[1:]],
        levels=replace(inputs.levels, key_levels={}), observed_at_utc=opening + timedelta(minutes=6)))
    assert not result.detected
    assert result.rejection_reason == "missing_opening_range_timestamps"


def test_orb_rejects_when_not_near_orh() -> None:
    inputs = _base_inputs()
    rows = [(c.open, c.high, c.low, c.close, c.volume) for c in inputs.candles]
    rows[-2] = (10.20, 10.25, 10.10, 10.20, 1400)
    result = detect_orb(replace(inputs, candles=_candles(rows)))
    assert result.detected is False
    assert result.rejection_reason == "price_not_near_orh"


def test_orb_rejects_when_opening_window_timestamps_missing() -> None:
    inputs = _base_inputs()
    candles = [replace(c, timestamp=None) for c in inputs.candles]
    levels = replace(inputs.levels, key_levels={})
    result = detect_orb(replace(inputs, candles=candles, levels=levels))
    assert result.detected is False
    assert result.rejection_reason == "missing_opening_range_timestamps"


@pytest.mark.parametrize("start,detected", [
    (datetime(2026, 3, 30, 13, 30, tzinfo=timezone.utc), True),
    (datetime(2026, 11, 3, 14, 30, tzinfo=timezone.utc), True),
    (datetime(2026, 3, 30, 14, 30, tzinfo=timezone.utc), False),
], ids=["daylight-open", "standard-open", "daylight-one-hour-late"])
def test_orb_measures_the_new_york_open_without_supplied_levels(start, detected):
    _ORB_RANGE_LOCK.clear()
    inputs = _base_inputs()
    candles = [replace(bar, timestamp=start + timedelta(minutes=index))
        for index, bar in enumerate(inputs.candles)]
    result = detect_orb(replace(inputs, candles=candles, levels=replace(inputs.levels, key_levels={})))
    assert result.detected is detected
    if detected:
        assert (result.trigger_level, result.stop_level, result.invalidation_level) == (10.30, 9.95, 9.95)
    else:
        assert result.rejection_reason == "missing_opening_range_timestamps"


@pytest.mark.parametrize("session,allowed", [
    ("OPENING_0_30", True), ("MORNING", True), ("RTH_OPEN", True),
    ("PRE", False), ("AH", False), ("UNKNOWN", False),
])
def test_orb_confirmation_recognizes_core_regular_session_labels(session, allowed):
    strategy = RossMomentumStrategyV1()
    assert strategy._session_guard_passed(symbol="ORB", pattern="P_ORB", session_label=session) is allowed


def test_orb_trade_structure_requires_canonical_orh_orl() -> None:
    pattern = type("Pattern", (), {"pattern_id": "P_ORB"})()
    trade = RossMomentumStrategyV1._build_trade_from_pattern(
        pattern,
        type("Inputs", (), {"candles": [], "levels": None, "indicators": None, "last_price": 10.0})(),
        selected_trigger={"trigger_price_reference": 10.3, "invalidation_price_reference": 9.95},
    )
    assert trade == (10.3, 9.95)
    blocked = RossMomentumStrategyV1._build_trade_from_pattern(
        pattern,
        type("Inputs", (), {"candles": [], "levels": None, "indicators": None, "last_price": 10.0})(),
        selected_trigger={"trigger_price_reference": None, "invalidation_price_reference": None},
    )
    assert blocked is None


def test_orb_uses_authoritative_macd_without_waiving_positive_gate() -> None:
    _ORB_RANGE_LOCK.clear()
    inputs = replace(_base_inputs(), news_context={'session_phase': 'MORNING'})
    for value, reason in ((0.25, None), (0.0, 'macd_not_positive'),
                          (-0.25, 'macd_not_positive'), (None, 'missing_macd'),
                          (float('nan'), 'missing_macd'), (float('inf'), 'missing_macd'),
                          (float('-inf'), 'missing_macd')):
        result = detect_orb(replace(inputs, indicators=replace(inputs.indicators, macd_line=value)))
        assert result.detected is (reason is None)
        assert result.rejection_reason == reason
        if reason:
            assert result.target_suggestion is None
    # Legacy explicit values retain precedence over a positive indicator.
    for context in ({'macd': -0.1}, {'macd_hist': -0.1}):
        result = detect_orb(replace(inputs, indicators=replace(inputs.indicators, macd_line=0.25),
                                    news_context=context))
        assert result.rejection_reason == 'macd_not_positive'


@pytest.mark.parametrize("wider_pause,expected_winner", [
    (False, "P_TREND_CONTINUATION_STAIR_STEP"),
    (True, "P_KEY_LEVEL_BREAK"),
])
def test_native_orb_target_preserves_genuine_full_registry_competition(
    wider_pause: bool, expected_winner: str,
) -> None:
    from src.core.engines.decision_engine import DecisionEngine
    from src.strategies.ross_momentum.decision_policy import validate_entry_contract
    from src.strategies.ross_momentum.patterns.pattern_registry import RossPatternRegistry
    _ORB_RANGE_LOCK.clear()
    inputs = _base_inputs()
    if wider_pause:
        # A genuine wider pause inside the completed opening range breaks the
        # Stair depth constraint, while preserving ORB's own range anchors.
        # Keep the original monotonic source above as a real Stair-winner case.
        candles = list(inputs.candles)
        candles[-2] = replace(candles[-2], low=9.96)
        inputs = replace(inputs, candles=candles)
    registry = RossPatternRegistry()
    results = registry.run(inputs)
    orb = next(r for r in results if r.setup_id == 'P_ORB')
    key = next(r for r in results if r.setup_id == 'P_KEY_LEVEL_BREAK')
    assert len(registry.patterns) == 33
    assert orb.detected and key.detected and key.confidence > orb.confidence
    assert validate_entry_contract(orb) == (True, 'ok')
    decision = DecisionEngine().compute_decision(symbol=inputs.symbol, levels={}, structure={},
        setups=[], pattern_results=results, session_context='REGULAR',
        entry_contract_validator=validate_entry_contract)
    stair = next(r for r in results if r.setup_id == 'P_TREND_CONTINUATION_STAIR_STEP')
    assert stair.detected is (not wider_pause)
    if wider_pause:
        assert stair.rejection_reason == 'pullback_too_deep'
    assert decision['selected_pattern_id'] == expected_winner
    assert (orb.trigger_level, orb.stop_level, orb.invalidation_level) == (10.3, 9.95, 9.95)
    assert key.target_suggestion != orb.target_suggestion
    assert not any(r['pattern_id'] == 'P_ORB' and r['reason'] == 'missing_target'
                   for r in decision['rejected_candidates'])
