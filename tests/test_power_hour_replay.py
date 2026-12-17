from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
import json

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import LifecycleIntent, PositionLifecycle, PositionLifecycleEngine, PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayEntryFill, SimReplayExitBar
from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
from src.market_data.session_pct_change import covered_opening_window
from src.risk.risk_engine import RiskEngine
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.intraday_replay import covered_regular_session_window
from src.strategies.power_hour.strategy import (
    PowerHourDiscoveryCandidate, PowerHourRangeExpansionReplayCandidate, PowerHourReplayCandidate,
)
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening


def _replay(measured_opening, monkeypatch, *, early_close=False, before_final_hour=False, minutes_before_close=60):
    opening, quote, _ = measured_opening
    day = date(2026, 11, 27 if early_close else 13)
    holidays = {date(2026, 11, 26)} if early_close else set()
    half_days = {day} if early_close else set()
    first_day = day - timedelta(days=2 if early_close else 1)
    configure_measured_replay(
        monkeypatch, "power_hour", MARKET_HOLIDAYS=holidays, MARKET_HALF_DAYS=half_days,
        MARKET_SESSION_COVERAGE=json.dumps(receipt(first_day.isoformat(), day.isoformat(),
                                                   holidays=holidays, halves=half_days)),
    )
    opened = datetime.combine(day, time(14, 30), timezone.utc)
    close = datetime.combine(day, time(18 if early_close else 21), timezone.utc)
    trigger_start = close - timedelta(minutes=minutes_before_close + int(before_final_hour))
    bars = tuple(
        Candle(10.20, 10.30, 10.10, 10.24, 1000, opened + timedelta(minutes=index))
        for index in range((trigger_start - opened) // timedelta(minutes=1))
    ) + (Candle(10.25, 10.45, 10.23, 10.40, 1500, trigger_start),)
    now = trigger_start + timedelta(minutes=1, seconds=2)
    history = replace(opening.history, bars=bars, request_spec=replace(opening.history.request_spec, duration_str="1 D"),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(), completed_at_utc=now.isoformat())
    quote = replace(quote, asof_utc=now, market_timestamp_utc=now - timedelta(seconds=1))
    return PowerHourReplayCandidate(opening.candidate, history, 2.0, timedelta(minutes=5)), quote, now, close


def _run(runner, entry, quote, now, *, mode=RunMode.SIM):
    return runner.process(strategy_key="power_hour", watchlist=[entry], snapshots={entry.symbol: quote},
                          session_label="RTH", timestamp_utc=now.isoformat(), mode=mode, session_phase="RTH_MID")


def _run_proxy(now):
    return StrategyRunner().process(
        strategy_key="power_hour", watchlist=[{"symbol": "TEST"}], snapshots={},
        session_label="RTH", timestamp_utc=now, mode=RunMode.SIM, session_phase="LATE",
    )


def test_power_hour_proxy_normalizes_equivalent_aware_timestamps(measured_opening, monkeypatch):
    configure_measured_replay(monkeypatch, "power_hour")
    canonical, = _run_proxy("2026-11-13T19:38:00+00:00")
    for alias in ("2026-11-13T19:38:00Z", "2026-11-13T14:38:00-05:00"):
        same, = _run_proxy(alias)
        assert same.synthetic and same.confidence == canonical.confidence


@pytest.mark.parametrize("invalid", [None, True, [], "", "2026-11-13T19:38:00"])
def test_power_hour_proxy_refuses_invalid_or_naive_clock(measured_opening, monkeypatch, invalid):
    configure_measured_replay(monkeypatch, "power_hour")
    assert not _run_proxy(invalid)


@pytest.mark.parametrize("early_close,quantity", [(False, 1), (True, 4)])
def test_power_hour_risk_owned_fill_protection_and_exit(measured_opening, monkeypatch, early_close, quantity):
    entry, quote, now, close = _replay(measured_opening, monkeypatch, early_close=early_close)
    runner = StrategyRunner()
    intent, = _run(runner, entry, quote, now)
    assert intent.synthetic and intent.setup_family_id == "SF_HIGH_OF_DAY_BREAK"
    assert intent.trigger_id == "XL_HOD_BREAK" and intent.stop_loss_price == 10.10
    assert intent.setup_metadata["session_high"] == 10.30
    assert intent.setup_metadata["session_close_utc"] == close.isoformat()
    assert not _run(runner, entry, quote, now)

    risk = RiskEngine()
    normal = risk.evaluate_trade_intent(intent)
    decision = risk.assess_simulated_trade_intent(intent, assessed_at=now)
    assert not normal.allowed and normal.execution_blocked
    assert decision.qualified and decision.max_simulated_quantity >= quantity
    positions = PositionLifecycleEngine()
    position = PositionLifecycle(symbol=intent.symbol, trader_type=intent.trader_type)
    assert positions.apply_intent(
        position, LifecycleIntent.OPEN, run_mode=RunMode.SIM, requested_quantity=quantity,
        strategy_owner=intent.strategy_name, stop_loss_price=intent.stop_loss_price,
        reason="Measured P07 replay", risk_approved=decision.qualified,
    ).accepted
    filled = position.current_size
    assert filled == (1 if quantity == 1 else 2)
    management = PostFillLifecycleEngine(run_mode="SIM")
    protection = management.activate_trade_management_after_fill(
        trade_id=intent.decision_id, symbol=intent.symbol, side=intent.direction, strategy_id=intent.strategy_name,
        intended_qty=quantity, filled_qty=filled, avg_fill_price=quote.ask, preserve_selected_protection=True,
        stop_loss_price=intent.stop_loss_price, take_profit_price=intent.take_profit_price,
    )
    assert protection["success"]
    stop = protection["installed_stop_metadata"]
    assert stop["quantity"] == filled and stop["trigger_price"] == 10.10
    assert stop["broker_order_id"] is None

    exit_close = 10.35 if early_close else 10.29
    exit_started = close - timedelta(minutes=1) if early_close else now + timedelta(minutes=1)
    bar = Candle(10.38, 10.41, 10.25, exit_close, 1300, exit_started)
    assessed = exit_started + timedelta(minutes=1)
    strategy = runner.strategies[0]
    assert strategy.replay_exit_reason(intent, bar=bar, assessed_at=exit_started, filled_at=now) is None
    reason = strategy.replay_exit_reason(intent, bar=bar, assessed_at=assessed, filled_at=now)
    assert reason == ("REPLAY_SESSION_CLOSE" if early_close else "REPLAY_HOD_FAILURE")
    assert management.record_exit_fill(trade_id=intent.decision_id, fill_price=bar.close,
                                       fill_time=assessed.isoformat(), actual_qty=filled, reason=reason)["success"]
    assert management.get_trade(intent.decision_id).filled_qty == 0
    assert positions.apply_intent(position, LifecycleIntent.FULL_EXIT, run_mode=RunMode.SIM,
                                  requested_quantity=filled, reason=reason).accepted
    assert position.state == PositionState.CLOSED and position.current_size == 0


@pytest.mark.parametrize("fault", ["before_final_hour", "at_close", "gap", "wick", "thin", "old_bar",
                                  "old_quote", "foreign_quote", "unconfirmed_history"])
def test_power_hour_rejects_unqualified_evidence(measured_opening, monkeypatch, fault):
    entry, quote, now, close = _replay(measured_opening, monkeypatch, before_final_hour=fault == "before_final_hour")
    history = entry.history
    bars = list(history.bars)
    if fault == "at_close":
        now = close
    if fault == "gap":
        del bars[1]
    if fault == "wick":
        bars[-1] = replace(bars[-1], close=10.30)
    if fault == "thin":
        bars[-1] = replace(bars[-1], volume=999)
    if fault == "old_bar":
        now += timedelta(minutes=1)
        quote = replace(quote, asof_utc=now, market_timestamp_utc=now)
    if fault == "old_quote":
        quote = replace(quote, market_timestamp_utc=now - timedelta(minutes=5))
    if fault == "foreign_quote":
        quote = replace(quote, con_id=999)
    if fault == "unconfirmed_history":
        history = replace(history, end_received=False)
    entry = replace(entry, history=replace(history, bars=tuple(bars)))
    assert not _run(StrategyRunner(), entry, quote, now)


@pytest.mark.parametrize("replay_type", [PowerHourReplayCandidate, PowerHourDiscoveryCandidate])
@pytest.mark.parametrize("fault", ["missing_candidate", "unhashable_contract"])
def test_power_hour_bad_replay_row_preserves_valid_peer(measured_opening, monkeypatch, replay_type, fault):
    entry, quote, now, _ = _replay(measured_opening, monkeypatch)
    invalid_row = None if fault == "missing_candidate" else replace(entry.candidate, con_id=[])
    if replay_type is PowerHourDiscoveryCandidate:
        invalid = replay_type(invalid_row, entry.history, entry.target_r, entry.maximum_hold, baseline_bars=5)
    else:
        invalid = replay_type(invalid_row, entry.history, entry.target_r, entry.maximum_hold)

    runner = StrategyRunner()
    intent, = runner.process(
        strategy_key="power_hour", watchlist=[invalid, entry], snapshots={entry.symbol: quote},
        session_label="RTH", timestamp_utc=now.isoformat(), mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert intent.synthetic and intent.trigger_id == "XL_HOD_BREAK"
    assert intent.setup_metadata["con_id"] == entry.candidate.con_id
    assert _run(runner, entry, quote, now) == []


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_power_hour_measured_evidence_stays_in_sim(measured_opening, monkeypatch, mode):
    entry, quote, now, _ = _replay(measured_opening, monkeypatch)
    assert not _run(StrategyRunner(), entry, quote, now, mode=mode)


@pytest.mark.parametrize("contradiction", [{"error_code": 162}, {"partial_count": 2}])
def test_power_hour_requires_a_successful_completed_history_receipt(measured_opening, monkeypatch, contradiction):
    entry, quote, now, _ = _replay(measured_opening, monkeypatch)
    invalid = replace(entry, history=replace(entry.history, **contradiction))
    runner = StrategyRunner()

    assert _run(runner, invalid, quote, now) == []
    intent, = _run(runner, entry, quote, now)
    assert intent.trigger_id == "XL_HOD_BREAK" and intent.synthetic


def test_early_close_window_uses_same_calendar_as_opening(measured_opening, monkeypatch):
    _, _, now, close = _replay(measured_opening, monkeypatch, early_close=True)
    regular = covered_regular_session_window(now)
    assert regular is not None and regular.current_close == close
    assert covered_opening_window(now) is None
    assert covered_regular_session_window(close) is None
    opening = covered_opening_window(regular.current_open)
    assert opening is not None and opening.fingerprint == regular.fingerprint


def _range_expansion(measured_opening, monkeypatch, *, early_close=False, before_final_hour=False):
    candidate, quote, now, close = _replay(measured_opening, monkeypatch, early_close=early_close,
                                          before_final_hour=before_final_hour)
    bars = list(candidate.history.bars)
    bars[0] = replace(bars[0], high=11.00)
    bars[-1] = Candle(10.26, 10.56, 10.17, 10.48, 1850, bars[-1].timestamp)
    history = replace(candidate.history, bars=tuple(bars))
    quote = replace(quote, last=10.48, bid=10.47, ask=10.49)
    return PowerHourRangeExpansionReplayCandidate(
        candidate.candidate, history, candidate.target_r, candidate.maximum_hold,
    ), quote, now, close


@pytest.mark.parametrize("early_close", [False, True])
def test_power_hour_range_expansion_uses_shared_market_replay(measured_opening, monkeypatch, early_close):
    entry, quote, now, close = _range_expansion(measured_opening, monkeypatch, early_close=early_close)
    intent, = _run(StrategyRunner(), entry, quote, now)
    assert intent.setup_family_id == "SF_RANGE_EXPANSION" and intent.trigger_id == "XL_RANGE_BREAK"
    assert intent.setup_metadata["range_high"] == 10.30 < entry.history.bars[0].high
    assert intent.stop_loss_price == intent.invalidation_level == 10.10
    assert intent.setup_metadata["baseline_mean_range"] == pytest.approx(0.20)
    assert intent.setup_metadata["trigger_bar_range"] == pytest.approx(0.39)
    cycle = SimMarketCycle(now, "RTH", "RTH_MID", (entry,), {entry.symbol: quote}, {intent.decision_id: 2})
    exit_started = close - timedelta(minutes=1) if early_close else now + timedelta(minutes=1)
    exit_close = 10.35 if early_close else 10.29
    bar = Candle(10.38, 10.41, 10.25, exit_close, 1300, exit_started)
    exit_cycle = SimMarketCycle(
        exit_started + timedelta(minutes=1), "RTH", "RTH_LATE",
        exit_bars={intent.decision_id: SimReplayExitBar(entry.candidate.con_id, bar)},
    )
    trade, = ReplayEngine().replay_market_cycles(strategy_key="power_hour", cycles=[cycle, exit_cycle],
                                                requested_quantity=4)
    assert trade.state == PositionState.CLOSED and trade.remaining == 0
    assert trade.initial_protection == trade.entry_filled == 2
    assert trade.exit_reason == ("REPLAY_SESSION_CLOSE" if early_close else "REPLAY_RANGE_EXPANSION_FAILED")


@pytest.mark.parametrize("fault", ["early", "ordinary_range", "wick_only", "thin", "invalidated", "stale", "foreign",
                                  "quote_inside", "sloped_baseline"])
def test_power_hour_range_expansion_fails_closed(measured_opening, monkeypatch, fault):
    entry, quote, now, _ = _range_expansion(measured_opening, monkeypatch, before_final_hour=fault == "early")
    bars = list(entry.history.bars)
    current = bars[-1]
    if fault == "ordinary_range":
        current = replace(current, high=10.38, close=10.36)
    if fault == "wick_only":
        current = replace(current, close=10.30)
    if fault == "thin":
        current = replace(current, volume=1000)
    if fault == "invalidated":
        current = replace(current, low=10.10)
    if fault == "stale":
        quote = replace(quote, market_timestamp_utc=now - timedelta(minutes=5))
    if fault == "foreign":
        quote = replace(quote, con_id=999)
    if fault == "quote_inside":
        quote = replace(quote, last=10.29, bid=10.28, ask=10.30)
    if fault == "sloped_baseline":
        bars[-3] = replace(bars[-3], high=10.35)
    bars[-1] = current
    entry = replace(entry, history=replace(entry.history, bars=tuple(bars)))
    assert not _run(StrategyRunner(), entry, quote, now)


@pytest.mark.parametrize("mode", [RunMode.READ_ONLY, RunMode.PAPER, RunMode.LIVE])
def test_power_hour_range_expansion_is_sim_only(measured_opening, monkeypatch, mode):
    entry, quote, now, _ = _range_expansion(measured_opening, monkeypatch)
    assert not _run(StrategyRunner(), entry, quote, now, mode=mode)


@pytest.mark.parametrize("fault", ["no_coverage", "override", "naive_clock", "premarket"])
def test_power_hour_regular_window_refuses_unreviewed_context(measured_opening, monkeypatch, fault):
    _, _, now, _ = _replay(measured_opening, monkeypatch)
    if fault == "no_coverage":
        configure_measured_replay(monkeypatch, "power_hour", MARKET_SESSION_COVERAGE="")
    elif fault == "override":
        monkeypatch.setenv("FORCE_SESSION", "RTH")
    elif fault == "naive_clock":
        now = now.replace(tzinfo=None)
    else:
        now = now.replace(hour=13)
    assert covered_regular_session_window(now) is None


@pytest.mark.parametrize("low", [10.10, 10.08])
def test_power_hour_hod_break_refuses_a_trigger_that_has_lost_its_stop(measured_opening, monkeypatch, low):
    entry, quote, now, _ = _replay(measured_opening, monkeypatch)
    bar = replace(entry.history.bars[-1], low=low)
    invalidated = replace(entry, history=replace(entry.history, bars=(*entry.history.bars[:-1], bar)))
    runner = StrategyRunner()
    assert not _run(runner, invalidated, quote, now)
    intent, = _run(runner, entry, quote, now)
    assert intent.trigger_id == "XL_HOD_BREAK" and intent.stop_loss_price == 10.10


@pytest.mark.parametrize("early_close", [False, True])
def test_power_hour_requires_a_full_post_entry_minute_before_actual_close(measured_opening, monkeypatch, early_close):
    entry, quote, too_late, close = _replay(
        measured_opening, monkeypatch, early_close=early_close, minutes_before_close=2,
    )
    assert _run(StrategyRunner(), entry, quote, too_late) == []

    last_start = close - timedelta(minutes=1)
    history = replace(entry.history, request_dispatched_at_utc=(last_start - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=last_start.isoformat())
    entry = replace(entry, history=history)
    quote = replace(quote, asof_utc=last_start, market_timestamp_utc=last_start)
    intent, = _run(StrategyRunner(), entry, quote, last_start)
    cycle = SimMarketCycle(last_start, "RTH", "RTH_LATE", (entry,), {entry.symbol: quote}, {intent.decision_id: 1})
    last_bar = Candle(10.38, 10.45, 10.31, 10.35, 1300, last_start)
    exit_cycle = SimMarketCycle(
        close, "RTH", "RTH_LATE",
        exit_bars={intent.decision_id: SimReplayExitBar(entry.candidate.con_id, last_bar)},
    )
    settled, = ReplayEngine().replay_market_cycles(
        strategy_key="power_hour", cycles=[cycle, exit_cycle], requested_quantity=1,
    )
    assert settled.state == PositionState.CLOSED and settled.remaining == 0
    assert settled.exit_reason == "REPLAY_SESSION_CLOSE" and settled.exit_filled_at == close


@pytest.mark.parametrize("early_close", [False, True])
@pytest.mark.parametrize("initial_fill", [0, 2])
def test_power_hour_expires_entry_without_fabricating_a_late_fill_or_exit(
    measured_opening, monkeypatch, early_close, initial_fill,
):
    entry, quote, now, close = _replay(measured_opening, monkeypatch, early_close=early_close)
    intent, = _run(StrategyRunner(), entry, quote, now)
    decision_id = intent.decision_id
    requested = SimMarketCycle(now, "RTH", "RTH_LATE", (entry,), {entry.symbol: quote}, {decision_id: initial_fill})
    last_start = close - timedelta(minutes=1)
    late = SimMarketCycle(
        last_start + datetime.resolution, "RTH", "RTH_LATE",
        later_entry_fills={decision_id: SimReplayEntryFill(entry.candidate.con_id, 4, quote.ask)},
    )
    trade, = ReplayEngine().replay_market_cycles(
        strategy_key="power_hour", cycles=[requested, late], requested_quantity=4,
    )
    assert trade.state == (PositionState.OPEN if initial_fill else PositionState.REJECTED)
    assert trade.expired_entry_quantity == 4 - initial_fill
    assert trade.remaining == trade.entry_filled == trade.initial_protection == trade.working_protection == initial_fill
    assert trade.exit_reason == (None if initial_fill else "SIM_ENTRY_EXPIRED_UNFILLED")
    assert trade.exit_fill_price is None and trade.exit_filled_at is None and trade.gross_realised_pnl is None
    assert trade.entry_filled_at == (now if initial_fill else None)


@pytest.mark.parametrize("early_close", [False, True])
def test_power_hour_pending_boundary_fill_can_close_on_the_last_owned_bar(measured_opening, monkeypatch, early_close):
    entry, quote, now, close = _replay(measured_opening, monkeypatch, early_close=early_close)
    intent, = _run(StrategyRunner(), entry, quote, now)
    decision_id = intent.decision_id
    requested = SimMarketCycle(now, "RTH", "RTH_LATE", (entry,), {entry.symbol: quote})
    last_start = close - timedelta(minutes=1)
    boundary = SimMarketCycle(
        last_start, "RTH", "RTH_LATE",
        later_entry_fills={decision_id: SimReplayEntryFill(entry.candidate.con_id, 2, quote.ask)},
    )
    repeated = replace(boundary, assessed_at=last_start + datetime.resolution)
    unfinished = [requested, boundary, repeated, SimMarketCycle(close, "RTH", "RTH_LATE")]
    held, = ReplayEngine().replay_market_cycles(strategy_key="power_hour", cycles=unfinished, requested_quantity=4)
    assert held.state == PositionState.OPEN
    assert held.entry_filled == held.initial_protection == held.working_protection == held.remaining == 2
    assert held.expired_entry_quantity == 2 and held.entry_filled_at == last_start
    assert held.exit_reason is None and held.gross_realised_pnl is None

    last_bar = Candle(10.38, 10.45, 10.31, 10.35, 1300, last_start)
    exit_cycle = replace(unfinished[-1], exit_bars={decision_id: SimReplayExitBar(entry.candidate.con_id, last_bar)})
    closed, = ReplayEngine().replay_market_cycles(
        strategy_key="power_hour", cycles=[*unfinished[:-1], exit_cycle], requested_quantity=4,
    )
    assert closed.state == PositionState.CLOSED and closed.remaining == closed.working_protection == 0
    assert closed.entry_filled == closed.initial_protection == closed.expired_entry_quantity == 2
    assert closed.exit_reason == "REPLAY_SESSION_CLOSE" and closed.exit_filled_at == close


@pytest.mark.parametrize("expansion", [True, False])
@pytest.mark.parametrize("early_close", [True, False])
def test_distinct_late_reference_breaks(measured_opening, monkeypatch, expansion, early_close):
    from src.strategies.power_hour.strategy import PowerHourExpansionReplayCandidate, PowerHourKeyLevelReplayCandidate

    base, quote, now, close = _range_expansion(measured_opening, monkeypatch, early_close=early_close)
    bars = list(base.history.bars)
    bars[0] = replace(bars[0], high=10.35)
    bars[20] = replace(bars[20], high=11.00)
    candidate = PowerHourExpansionReplayCandidate if expansion else PowerHourKeyLevelReplayCandidate
    entry = candidate(base.candidate, replace(base.history, bars=tuple(bars)), base.target_r, base.maximum_hold)
    runner = StrategyRunner()
    intent, = _run(runner, entry, quote, now)
    family = "SF_POWER_HOUR_EXPANSION" if expansion else "SF_KEY_LEVEL_BREAK"
    assert (intent.setup_family_id, intent.trigger_id) == (family, "XL_RANGE_BREAK")
    assert intent.setup_metadata["reference_high"] == (10.30 if expansion else 10.35)
    assert not _run(runner, entry, quote, now)
    for mode in (RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY):
        assert not _run(StrategyRunner(), entry, quote, now, mode=mode)
    enter = SimMarketCycle(now, "RTH", "RTH_LATE", (entry,), {entry.symbol: quote}, {intent.decision_id: 2})
    exit_at = close - timedelta(minutes=1) if early_close else now + timedelta(minutes=1)
    exit_bar = Candle(10.38, 10.41, 10.25, 10.36 if early_close else 10.29, 1300, exit_at)
    exit_cycle = SimMarketCycle(exit_at + timedelta(minutes=1), "RTH", "RTH_LATE",
        exit_bars={intent.decision_id: SimReplayExitBar(base.candidate.con_id, exit_bar)})
    trade, = ReplayEngine().replay_market_cycles(strategy_key="power_hour", cycles=[enter, exit_cycle],
                                                requested_quantity=4)
    assert trade.initial_protection == trade.entry_filled == 2
    assert trade.state == PositionState.CLOSED and trade.remaining == 0
    assert trade.exit_reason == ("REPLAY_SESSION_CLOSE" if early_close else "REPLAY_LEVEL_FAILURE")

    for fault in ({"volume": 1000}, {"close": 10.30}, {"low": 10.10}):
        fault_bars = (*bars[:-1], replace(bars[-1], **fault))
        broken = replace(entry, history=replace(entry.history, bars=fault_bars))
        assert not _run(StrategyRunner(), broken, quote, now)


def test_replay_fill_must_follow_entry_assessment(measured_opening, monkeypatch):
    entry, quote, now = _replay(measured_opening, monkeypatch)[:3]
    runner = StrategyRunner()
    intent, = _run(runner, entry, quote, now)
    strategy = runner.strategies[0]
    bar = Candle(10.40, 10.45, intent.stop_loss_price, 10.40, 1200, now + timedelta(minutes=1))
    kwargs = dict(bar=bar, assessed_at=bar.timestamp + timedelta(minutes=1))
    early = now - timedelta(microseconds=1)
    assert datetime.fromisoformat(intent.setup_metadata["trigger_completed_at_utc"]) < early
    assert strategy.replay_exit_reason(intent, filled_at=early, **kwargs) is None
    assert strategy.replay_exit_reason(intent, filled_at=now, **kwargs)
    intent.setup_metadata.pop("entry_assessed_at_utc")
    assert strategy.replay_exit_reason(intent, filled_at=now, **kwargs) is None
