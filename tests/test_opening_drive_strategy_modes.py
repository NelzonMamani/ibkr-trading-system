from dataclasses import fields, replace
from datetime import datetime, timedelta, timezone
import json

import pytest

from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import LifecycleIntent, PositionLifecycle, PositionLifecycleEngine, PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.domain.market_snapshot import MarketSnapshot
from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
from src.ibkr.market_data_client import HistoricalDataResult, historical_request_spec
from src.market_data.candidate_identity import CandidateIdentity
from src.risk.risk_engine import RiskEngine
from src.scanner.result_models import CandidateMetrics
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.opening_drive.strategy import (
    OpeningDriveExpansionReplayCandidate, OpeningDriveFirstPullbackReplayCandidate,
    OpeningDriveReplayCandidate, OpeningDriveStrategy,
)
from test_next_session_catalyst import receipt


@pytest.mark.parametrize("mode", tuple(RunMode))
def test_runner_distinguishes_the_opening_drive_simulation(mode: RunMode) -> None:
    set_config_overrides({
        "SELECTED_STRATEGY": "opening_drive",
        "RUN_MODE": mode.value,
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    try:
        runner = StrategyRunner()
        assert len(runner.strategies) == 1
        assert isinstance(runner.strategies[0], OpeningDriveStrategy)

        def process():
            return runner.process(
                strategy_key="opening_drive",
                watchlist=[{"symbol": "TEST"}],
                snapshots={},
                session_label="RTH",
                timestamp_utc="2026-11-13T14:38:00+00:00",
                mode=mode,
                session_phase="MORNING",
            )

        intents = process()
        if mode == RunMode.SIM:
            assert len(intents) == 1
            assert intents[0].synthetic
            assert intents[0].strategy_name == "OpeningDriveStrategy"
            assert intents == process()
        else:
            assert intents == []
    finally:
        set_config_overrides(None)


def configure_measured_replay(monkeypatch, strategy_key, **overrides):
    monkeypatch.setenv("TRADING_DEFAULT_CAPITAL", "1000")
    set_config_overrides({
        "SELECTED_STRATEGY": strategy_key, "RUN_MODE": "SIM", "LIVE_EXECUTION_PROBE_MODE": False,
        "MARKET_SESSION_COVERAGE": json.dumps(receipt("2026-11-12", "2026-11-13")),
        "SESSION_PHASE_OVERRIDE": "", "RISK_PROFILE": "NORMAL",
        "RISK_MAX_POSITION_SIZE": 4,
        "FORCE_RISK_APPROVAL_FOR_TRADE_READY": False, "FORCE_EXECUTION_ON_TRADE_READY": False,
        **overrides,
    })


@pytest.fixture
def measured_opening(monkeypatch):
    configure_measured_replay(monkeypatch, "opening_drive")
    opened = datetime(2026, 11, 13, 14, 30, tzinfo=timezone.utc)
    acquired = opened + timedelta(minutes=6, seconds=2)
    bars = tuple(
        Candle(10.20, 10.30, 10.10, 10.24, 1000, opened + timedelta(minutes=index))
        for index in range(5)
    ) + (Candle(10.26, 10.42, 10.25, 10.40, 1500, opened + timedelta(minutes=5)),)
    row = CandidateMetrics(**{
        **{key.name: None for key in fields(CandidateMetrics)},
        "symbol": "TEST", "con_id": 42, "reference_price": 9.9, "rvol": 2.5,
        "halted": False, "ssr": False, "data_quality_ok": True,
    })
    identity = CandidateIdentity(symbol=row.symbol, con_id=row.con_id, sec_type="STK", currency="USD")
    request = historical_request_spec(end_date_time="", duration_str="1800 S", bar_size_setting="1 min",
                                      what_to_show="TRADES", use_rth=1, format_date=2,
                                      keep_up_to_date=False, chart_options=[])
    history = HistoricalDataResult(
        "COMPLETE_BARS", bars=bars, end_received=True, request_id=117,
        contract_identity=identity, dispatched_contract_identity=identity, request_spec=request,
        request_dispatched_at_utc=(acquired - timedelta(seconds=1)).isoformat(),
        completed_at_utc=acquired.isoformat(),
    )
    quote = MarketSnapshot(
        symbol=row.symbol, con_id=row.con_id, last=10.40, bid=10.39, ask=10.41, asof_utc=acquired,
        market_timestamp_utc=acquired - timedelta(seconds=1), timestamp_source="LAST_TRADE",
        returned_market_data_type="LIVE", market_data_type_confirmed=True, snapshot_complete=True,
    )
    try:
        yield OpeningDriveReplayCandidate(row, history, target_r=2.0, maximum_hold=timedelta(minutes=5)), quote, acquired
    finally:
        set_config_overrides(None)


def _run_replay(runner, entry, quote, assessed_at, *, mode=RunMode.SIM):
    return runner.process(strategy_key="opening_drive", watchlist=[entry], snapshots={entry.symbol: quote},
                          session_label="RTH", timestamp_utc=assessed_at.isoformat(),
                          mode=mode, session_phase="RTH_OPEN")


@pytest.fixture
def measured_opening_pullback(measured_opening):
    opening, quote, _ = measured_opening
    start = opening.history.bars[0].timestamp
    bars = (
        Candle(10.00, 10.22, 9.98, 10.20, 1000, start),
        Candle(10.20, 10.66, 10.17, 10.60, 1300, start + timedelta(minutes=1)),
        Candle(10.56, 10.58, 10.37, 10.45, 700, start + timedelta(minutes=2)),
        Candle(10.44, 10.50, 10.34, 10.40, 700, start + timedelta(minutes=3)),
        Candle(10.46, 10.64, 10.39, 10.61, 1500, start + timedelta(minutes=4)),
    )
    now = start + timedelta(minutes=5, seconds=2)
    history = replace(opening.history, bars=bars,
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    candidate = OpeningDriveFirstPullbackReplayCandidate(
        opening.candidate, history, opening.target_r, opening.maximum_hold,
    )
    quote = replace(quote, last=10.62, bid=10.61, ask=10.63, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    return candidate, quote, now


def test_opening_first_pullback_replays_below_the_initial_high(measured_opening_pullback):
    entry, quote, now = measured_opening_pullback
    runner = StrategyRunner()
    intent, = _run_replay(runner, entry, quote, now)
    assert intent.synthetic and (intent.setup_family_id, intent.trigger_id) == ("FIRST_PULLBACK", "PULLBACK_HIGH_BREAK")
    assert intent.stop_loss_price == intent.invalidation_level == 10.34
    assert intent.setup_metadata["pullback_high"] == 10.58 < entry.history.bars[1].high
    assert intent.setup_metadata["trigger_completed_at_utc"] == (now - timedelta(seconds=2)).isoformat()
    assert intent.take_profit_price == pytest.approx(11.21)
    assert _run_replay(runner, entry, quote, now) == []

    cycle = SimMarketCycle(now, "RTH", "RTH_OPEN", (entry,), {entry.symbol: quote}, {intent.decision_id: 2})
    exit_bar = Candle(10.62, 10.66, 10.53, 10.56, 1300, now + timedelta(minutes=1))
    exit_cycle = SimMarketCycle(
        exit_bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
        exit_bars={intent.decision_id: SimReplayExitBar(entry.candidate.con_id, exit_bar)},
    )
    trade, = ReplayEngine().replay_market_cycles(
        strategy_key="opening_drive", cycles=[cycle, exit_cycle], requested_quantity=4,
    )
    assert trade.state == PositionState.CLOSED and trade.remaining == 0
    assert trade.initial_protection == trade.entry_filled == 2
    assert trade.exit_reason == "REPLAY_OPENING_PULLBACK_FAILED"


@pytest.mark.parametrize("fault", ["opening_impulse", "thin", "stop_lost", "unchallenged_high",
                                   "quote_precedes_rebound", "stale_above_rebound"])
def test_opening_first_pullback_refuses_near_misses_before_consuming(measured_opening_pullback, fault):
    entry, quote, now = measured_opening_pullback
    first, impulse, pullback_a, pullback_b, rebound = entry.history.bars
    bad_quote, assessed = quote, now
    if fault == "opening_impulse":
        first = replace(first, open=10.21)
    elif fault == "thin":
        rebound = replace(rebound, volume=1150)
    elif fault == "stop_lost":
        rebound = replace(rebound, low=pullback_b.low)
    elif fault == "unchallenged_high":
        bad_quote = replace(quote, bid=pullback_a.high)
    elif fault == "quote_precedes_rebound":
        bad_quote = replace(quote, market_timestamp_utc=rebound.timestamp + timedelta(seconds=59))
    else:
        assessed += timedelta(minutes=1)
        bad_quote = replace(quote, asof_utc=assessed, market_timestamp_utc=assessed - timedelta(seconds=1))
    invalid = replace(entry, history=replace(entry.history, bars=(first, impulse, pullback_a, pullback_b, rebound)))
    runner = StrategyRunner()
    assert _run_replay(runner, invalid, bad_quote, assessed) == []
    assert len(_run_replay(runner, entry, quote, now)) == 1


@pytest.mark.parametrize("market_type", ["DELAYED", "FROZEN", "DELAYED_FROZEN"])
def test_p05_runner_refuses_conflicting_actual_quote_feed(measured_opening, market_type):
    entry, quote, now = measured_opening
    runner = StrategyRunner()
    conflicting = replace(quote, market_data_type=market_type)

    assert _run_replay(runner, entry, conflicting, now) == []
    confirmed = replace(quote, market_data_type="LIVE", requested_market_data_type="DELAYED")
    intent, = _run_replay(runner, entry, confirmed, now)
    assert intent.synthetic and intent.trigger_id == "XL_ORB_BREAK"


@pytest.mark.parametrize("fault", ["broker_error", "malformed_errors", "timeout", "missing_end_receipt"])
def test_p05_runner_refuses_contradictory_quote_completion(measured_opening, fault):
    entry, quote, now = measured_opening
    completed = replace(quote, completion_reason="snapshot_end", snapshot_completed_at_utc=now.isoformat())
    if fault == "broker_error":
        invalid = replace(completed, broker_errors=[{"code": 10167, "req_id": 118}])
    elif fault == "malformed_errors":
        invalid = replace(completed, broker_errors=None)
    elif fault == "timeout":
        invalid = replace(completed, completion_reason="timeout")
    else:
        invalid = replace(completed, snapshot_completed_at_utc=None)

    runner = StrategyRunner()
    assert _run_replay(runner, entry, invalid, now) == []
    intent, = _run_replay(runner, entry, completed, now)
    assert intent.synthetic and intent.trigger_id == "XL_ORB_BREAK"


@pytest.mark.parametrize("fault", ["incomplete_range", "previous_session", "forming", "foreign_history",
                                  "foreign_quote", "stale_quote", "wide_spread", "touch", "entered_range"])
def test_runner_refuses_unqualified_measured_opening_drive_without_scaffold_fallback(measured_opening, fault):
    entry, quote, now = measured_opening
    bars = list(entry.history.bars)
    if fault == "incomplete_range":
        del bars[1]
    if fault == "previous_session":
        bars = [replace(bar, timestamp=bar.timestamp - timedelta(days=1)) for bar in bars]
    if fault == "forming":
        bars[-1] = replace(bars[-1], timestamp=now)
    if fault == "foreign_history":
        entry = replace(entry, history=replace(entry.history, dispatched_contract_identity=
                                               replace(entry.history.contract_identity, con_id=99)))
    if fault == "foreign_quote":
        quote = replace(quote, con_id=99)
    if fault == "stale_quote":
        quote = replace(quote, market_timestamp_utc=now - timedelta(seconds=61))
    if fault == "wide_spread":
        quote = replace(quote, ask=10.60)
    if fault == "touch":
        bars[-1] = replace(bars[-1], high=10.30, close=10.30)
    if fault == "entered_range":
        quote = replace(quote, bid=10.30)
    entry = replace(entry, history=replace(entry.history, bars=tuple(bars)))
    assert _run_replay(StrategyRunner(), entry, quote, now) == []


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_measured_opening_drive_does_not_admit_non_sim_modes(measured_opening, mode):
    entry, quote, now = measured_opening
    assert _run_replay(StrategyRunner(), entry, quote, now, mode=mode) == []


def test_measured_opening_drive_freezes_range_and_deduplicates_the_first_break(measured_opening):
    entry, quote, now = measured_opening
    runner = StrategyRunner()
    touched = replace(entry.history.bars[-1], high=10.30, close=10.30)
    assert _run_replay(runner, replace(entry, history=replace(entry.history,
                       bars=entry.history.bars[:-1] + (touched,))), quote, now) == []
    revised_opening = (replace(entry.history.bars[0], high=10.32),) + entry.history.bars[1:]
    assert _run_replay(runner, replace(entry, history=replace(entry.history, bars=revised_opening)), quote, now) == []
    intent, = _run_replay(runner, entry, quote, now)
    assert intent.synthetic and intent.setup_family_id == "OPENING_RANGE_BREAKOUT" and intent.trigger_id == "XL_ORB_BREAK"
    assert intent.stop_loss_price == intent.invalidation_level == 10.10
    assert intent.setup_metadata["range_completed_at_utc"] == "2026-11-13T14:35:00+00:00"
    assert intent.setup_metadata["trigger_completed_at_utc"] == "2026-11-13T14:36:00+00:00"
    assert _run_replay(runner, entry, quote, now) == []


@pytest.mark.parametrize("gap", [0, 1], ids=["already-broken", "missing-post-range-bar"])
def test_opening_drive_replay_requires_the_first_contiguous_break(measured_opening, gap):
    entry, quote, now = measured_opening
    later = now + timedelta(minutes=1 + gap)
    repeated = replace(entry.history.bars[-1], timestamp=later - timedelta(minutes=1, seconds=2))
    entry = replace(entry, history=replace(entry.history, completed_at_utc=later.isoformat(),
                                           bars=entry.history.bars + (repeated,)))
    quote = replace(quote, asof_utc=later, market_timestamp_utc=later - timedelta(seconds=1))
    assert _run_replay(StrategyRunner(), entry, quote, later) == []


@pytest.mark.parametrize("quantity", [1, 4], ids=["full-fill", "partial-fill"])
@pytest.mark.parametrize("target_r", [1.5, 2.0], ids=["hypothesis-1.5R", "hypothesis-2R"])
def test_measured_opening_drive_replays_risk_owned_stop_and_explicit_exit(measured_opening, quantity, target_r):
    entry, quote, now = measured_opening
    runner = StrategyRunner()
    intent, = _run_replay(runner, replace(entry, target_r=target_r), quote, now)
    assert intent.take_profit_price == pytest.approx(quote.ask + target_r * (quote.ask - intent.stop_loss_price))
    risk = RiskEngine()
    ordinary = risk.evaluate_trade_intent(intent)
    assert not ordinary.allowed and ordinary.execution_blocked
    decision = risk.assess_simulated_trade_intent(intent, assessed_at=now)
    assert decision.qualified and decision.max_simulated_quantity >= quantity, decision

    position = PositionLifecycle(symbol=intent.symbol, trader_type=intent.trader_type)
    positions = PositionLifecycleEngine()
    opened = positions.apply_intent(
        position, LifecycleIntent.OPEN, run_mode=RunMode.SIM, requested_quantity=quantity,
        strategy_owner=intent.strategy_name, stop_loss_price=intent.stop_loss_price,
        reason="Measured P05 replay", risk_approved=decision.qualified,
    )
    assert opened.accepted
    assert position.state == (PositionState.OPEN if quantity == 1 else PositionState.PARTIALLY_FILLED)
    filled = position.current_size
    assert filled == (1 if quantity == 1 else 2)

    managed = PostFillLifecycleEngine(run_mode="SIM")
    protected = managed.activate_trade_management_after_fill(
        trade_id=intent.decision_id, symbol=intent.symbol, side=intent.direction, strategy_id=intent.strategy_name,
        intended_qty=quantity, filled_qty=filled, avg_fill_price=quote.ask, preserve_selected_protection=True,
        stop_loss_price=intent.stop_loss_price, take_profit_price=intent.take_profit_price,
    )
    assert protected["success"]
    stop = protected["installed_stop_metadata"]
    assert stop["quantity"] == filled and stop["trigger_price"] == 10.10 and stop["status"] == "REGISTERED"
    assert stop["broker_order_id"] is None

    exit_bar = Candle(10.40, 10.41, 10.25, 10.28, 1400, now + timedelta(minutes=1))
    strategy = runner.strategies[0]
    assert strategy.replay_exit_reason(intent, bar=exit_bar, assessed_at=exit_bar.timestamp, filled_at=now) is None
    exit_at = exit_bar.timestamp + timedelta(minutes=1)
    reason = strategy.replay_exit_reason(intent, bar=exit_bar, assessed_at=exit_at, filled_at=now)
    assert reason == "REPLAY_RANGE_FAILURE"
    eliminated = managed.record_exit_fill(trade_id=intent.decision_id, fill_price=exit_bar.close,
                                         fill_time=exit_at.isoformat(), actual_qty=filled, reason=reason)
    assert eliminated["success"] and managed.get_trade(intent.decision_id).filled_qty == 0
    closed = positions.apply_intent(position, LifecycleIntent.FULL_EXIT, run_mode=RunMode.SIM,
                                    requested_quantity=filled, reason=reason)
    assert closed.accepted and position.state == PositionState.CLOSED and position.current_size == 0


def test_simulated_risk_assessment_preserves_the_circuit_breaker(measured_opening):
    entry, quote, now = measured_opening
    intent, = _run_replay(StrategyRunner(), entry, quote, now)
    risk = RiskEngine()
    risk.stop_controller.trip_breaker("replay-test", reason="loss ceiling", source="test")
    decision = risk.assess_simulated_trade_intent(intent, assessed_at=now)
    assert not decision.qualified and decision.max_simulated_quantity == 0
    assert "CIRCUIT_BREAKER_TRIPPED" in decision.reason_codes


@pytest.mark.parametrize("fault", ["non_synthetic", "forced", "naive_clock"])
def test_simulated_risk_assessment_requires_synthetic_unforced_evidence(measured_opening, fault):
    entry, quote, now = measured_opening
    intent, = _run_replay(StrategyRunner(), entry, quote, now)
    if fault == "non_synthetic":
        intent.synthetic = False
    if fault == "forced":
        intent.force_execute = True
    if fault == "naive_clock":
        now = now.replace(tzinfo=None)
    with pytest.raises(ValueError, match="Simulation risk assessment requires"):
        RiskEngine().assess_simulated_trade_intent(intent, assessed_at=now)


@pytest.mark.parametrize("mode", ["PAPER", "READ_ONLY", "LIVE"])
def test_measured_replay_risk_cannot_be_requested_in_other_modes(measured_opening, mode):
    entry, quote, now = measured_opening
    intent, = _run_replay(StrategyRunner(), entry, quote, now)
    set_config_overrides({"RUN_MODE": mode, "EXECUTION_ENABLED": False})
    with pytest.raises(ValueError, match="synthetic SIM intent"):
        RiskEngine().assess_simulated_trade_intent(intent, assessed_at=now)


@pytest.mark.parametrize("filled", [0, 1], ids=["unfilled", "partially-filled"])
def test_measured_opening_drive_replays_expiry_without_retiring_filled_exposure(measured_opening, filled):
    entry, quote, now = measured_opening
    intent, = _run_replay(StrategyRunner(), entry, quote, now)
    risk = RiskEngine().assess_simulated_trade_intent(intent, assessed_at=now)
    assert risk.qualified and risk.max_simulated_quantity >= 2
    cutoff = datetime.fromisoformat(intent.setup_metadata["opening_cutoff_utc"])
    replay_clock = cutoff - timedelta(microseconds=1)
    owner = PositionLifecycleEngine(now_fn=lambda: replay_clock)
    position = PositionLifecycle(symbol=intent.symbol, trader_type=intent.trader_type)
    opened = owner.apply_intent(
        position, LifecycleIntent.OPEN, run_mode=RunMode.SIM, requested_quantity=2,
        filled_quantity_override=filled, fill_status_override="PARTIAL" if filled else "PENDING",
        strategy_owner=intent.strategy_name, entry_intent_id=intent.decision_id,
        reason="Measured opening-range entry awaiting a simulated fill", risk_approved=risk.qualified,
    )
    assert opened.accepted
    early = owner.expire_simulated_entry(position, run_mode=RunMode.SIM, expires_at=cutoff)
    assert not early.accepted
    replay_clock = cutoff
    assert not owner.expire_simulated_entry(position, run_mode=RunMode.PAPER, expires_at=cutoff).accepted
    expired = owner.expire_simulated_entry(position, run_mode=RunMode.SIM, expires_at=cutoff)
    if filled:
        assert not expired.accepted and position.state == PositionState.PARTIALLY_FILLED
        assert position.current_size == filled
    else:
        assert early.rejection_reason_code == "SIM_ENTRY_EXPIRY_NOT_DUE"
        assert expired.accepted and position.state == PositionState.REJECTED
        assert expired.transitions[0].fill_status == "EXPIRED"
        assert not position.current_size and position.active_stop_order_id is None
        assert not owner.expire_simulated_entry(position, run_mode=RunMode.SIM, expires_at=cutoff).accepted


@pytest.mark.parametrize(("variant", "expected"), [
    ("stop_and_target", "REPLAY_RANGE_LOW_STOP"), ("target", "REPLAY_TARGET"), ("expired", "REPLAY_TIME_STOP"),
    ("cutoff", "REPLAY_OPENING_CUTOFF"), ("hold", None),
])
def test_measured_opening_drive_replay_exit_uses_post_fill_completed_bar(measured_opening, variant, expected):
    entry, quote, filled_at = measured_opening
    runner = StrategyRunner()
    intent, = _run_replay(runner, entry, quote, filled_at)
    begun = filled_at + timedelta(minutes=1)
    high, low = 10.45, 10.35
    if variant in {"stop_and_target", "target"}:
        high = intent.take_profit_price
    if variant == "stop_and_target":
        low = intent.stop_loss_price
    if variant == "expired":
        begun = filled_at + timedelta(minutes=4)
    if variant == "cutoff":
        begun = datetime.fromisoformat(intent.setup_metadata["opening_cutoff_utc"]) - timedelta(minutes=1)
    bar = Candle(10.40, high, low, 10.40, 1200, begun)
    assert runner.strategies[0].replay_exit_reason(intent, bar=bar, assessed_at=begun + timedelta(minutes=1),
                                                   filled_at=filled_at) == expected


def test_p05_trade_must_follow_the_opening_break_bar_close(measured_opening):
    entry, quote, now = measured_opening
    bar_end = entry.history.bars[-1].timestamp + timedelta(minutes=1)
    for trade_time, accepted in (
        (bar_end - timedelta(microseconds=1), False), (bar_end, True),
    ):
        snapshot = replace(quote, market_timestamp_utc=trade_time)
        assert bool(_run_replay(StrategyRunner(), entry, snapshot, now)) is accepted


@pytest.mark.parametrize("stop_event", ["trigger_touches_floor", "prior_bar_breaches_floor"])
def test_opening_range_stop_event_invalidates_the_first_break(measured_opening, stop_event):
    replay, quote, now = measured_opening
    bars = list(replay.history.bars)
    if stop_event == "trigger_touches_floor":
        bars[-1] = replace(bars[-1], low=10.10)
    else:
        break_bar = bars[-1]
        bars[-1] = Candle(10.25, 10.29, 10.09, 10.24, 1000, break_bar.timestamp)
        bars.append(replace(break_bar, timestamp=break_bar.timestamp + timedelta(minutes=1)))
        now += timedelta(minutes=1)
        quote = replace(quote, asof_utc=now, market_timestamp_utc=now - timedelta(seconds=1))
    history = replace(replay.history, bars=tuple(bars),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    assert _run_replay(StrategyRunner(), replace(replay, history=history), quote, now) == []


def test_replay_fill_must_follow_entry_assessment(measured_opening):
    entry, quote, now = measured_opening
    runner = StrategyRunner()
    intent, = _run_replay(runner, entry, quote, now)
    strategy = runner.strategies[0]
    bar = Candle(10.40, 10.45, intent.stop_loss_price, 10.40, 1200, now + timedelta(minutes=1))
    kwargs = dict(bar=bar, assessed_at=bar.timestamp + timedelta(minutes=1))
    early = now - timedelta(microseconds=1)
    assert datetime.fromisoformat(intent.setup_metadata["trigger_completed_at_utc"]) < early
    assert strategy.replay_exit_reason(intent, filled_at=early, **kwargs) is None
    assert strategy.replay_exit_reason(intent, filled_at=now, **kwargs)
    intent.setup_metadata.pop("entry_assessed_at_utc")
    assert strategy.replay_exit_reason(intent, filled_at=now, **kwargs) is None


def _opening_universe(measured_opening, count):
    original, quote, now = measured_opening
    watchlist, snapshots = [], {}
    for i in range(count):
        symbol = f"OD{chr(65+i)}"
        row = replace(original.candidate, symbol=symbol, con_id=100+i,
                      watchlist_eligible=True, focus_eligible=True, execution_eligible=True)
        identity = replace(original.history.contract_identity, symbol=symbol, con_id=row.con_id)
        history = replace(original.history, contract_identity=identity, dispatched_contract_identity=identity)
        watchlist.append(replace(original, candidate=row, history=history))
        snapshots[symbol] = replace(quote, symbol=symbol, con_id=row.con_id)
    return watchlist, snapshots, now


def _opening_cycle(runner, watchlist, snapshots, now):
    return runner.process(strategy_key="opening_drive", watchlist=watchlist, snapshots=snapshots,
                          session_label="RTH", timestamp_utc=now.isoformat(),
                          mode=RunMode.SIM, session_phase="RTH_OPEN")


def test_opening_replay_honors_scanner_priority_and_focus_before_trigger(measured_opening):
    rows, snapshots, now = _opening_universe(measured_opening, 7)
    rows.reverse()
    # The first focus member is eligible but does not break. Rank six cannot
    # jump into the same scan's focus because of a subsequent trigger failure.
    first = rows[0]
    bars = first.history.bars
    rows[0] = replace(first, history=replace(first.history,
        bars=bars[:-1] + (replace(bars[-1], close=10.30),)))
    runner = StrategyRunner()
    intents = _opening_cycle(runner, rows, snapshots, now)
    assert [intent.symbol for intent in intents] == [row.symbol for row in rows[1:5]]
    assert [intent.setup_metadata["focus_position"] for intent in intents] == [2, 3, 4, 5]
    # The unselected rows remain usable in a later watchlist.
    later = _opening_cycle(runner, rows[5:], snapshots, now)
    assert [intent.symbol for intent in later] == [row.symbol for row in rows[5:]]


def test_opening_replay_preserves_watchlist_boundary_before_focus_filter(measured_opening):
    rows, snapshots, now = _opening_universe(measured_opening, 16)
    for index in range(14):
        rows[index] = replace(rows[index], candidate=replace(rows[index].candidate, focus_eligible=False))
    result, = _opening_cycle(StrategyRunner(), rows, snapshots, now)
    assert result.symbol == rows[14].symbol
    assert result.setup_metadata["watchlist_position"] == 15
    assert result.setup_metadata["focus_position"] == 1


@pytest.mark.parametrize("flag", ["watchlist_eligible", "focus_eligible", "execution_eligible"])
@pytest.mark.parametrize("bad", [False, 1, "yes"])
def test_opening_replay_respects_retained_scanner_veto(measured_opening, flag, bad):
    rows, snapshots, now = _opening_universe(measured_opening, 2)
    rows[0] = replace(rows[0], candidate=replace(rows[0].candidate, **{flag: bad}))
    result, = _opening_cycle(StrategyRunner(), rows, snapshots, now)
    assert result.symbol == rows[1].symbol


def test_opening_setup_variants_share_one_focus_slot(measured_opening):
    rows, snapshots, now = _opening_universe(measured_opening, 6)
    intents = _opening_cycle(StrategyRunner(), [rows[0], *rows], snapshots, now)
    assert [intent.symbol for intent in intents] == [row.symbol for row in rows[:5]]


def test_scanner_denial_cannot_be_bypassed_by_an_alternate_template(measured_opening):
    rows, snapshots, now = _opening_universe(measured_opening, 2)
    denied = replace(rows[0], candidate=replace(rows[0].candidate, execution_eligible=False))
    for watchlist in ([denied, *rows], [*rows, denied]):
        intent, = _opening_cycle(StrategyRunner(), watchlist, snapshots, now)
        assert intent.symbol == rows[1].symbol


def test_opening_focus_precedes_portfolio_risk_and_owned_protection(measured_opening, monkeypatch):
    rows, snapshots, now = _opening_universe(measured_opening, 6)
    configure_measured_replay(monkeypatch, "opening_drive", RISK_MAX_OPEN_POSITIONS=6,
                              RISK_ACCOUNT_EQUITY=10000.0)
    completed = rows[0].history.bars[-1].timestamp + timedelta(minutes=1)
    fills = {f"P05:{row.candidate.con_id}:{completed.isoformat()}": 2 for row in rows}
    opened = SimMarketCycle(now, "RTH", "RTH_OPEN", tuple(rows), snapshots, fills)
    trades = ReplayEngine().replay_market_cycles(
        strategy_key="opening_drive", cycles=(opened,), requested_quantity=4)
    assert [trade.decision_id for trade in trades] == list(fills)[:5]
    assert all(trade.entry_filled == trade.working_protection == 2 for trade in trades)


@pytest.mark.parametrize("revised_first", [False, True])
def test_opening_focus_rejects_contradictory_initial_ranges_without_consuming_the_peer(
        measured_opening, revised_first):
    rows, snapshots, now = _opening_universe(measured_opening, 2)
    original, peer = rows
    bars = original.history.bars
    revised = replace(original, history=replace(
        original.history, bars=(replace(bars[0], low=10.09), *bars[1:]),
    ))
    variants = [revised, original] if revised_first else [original, revised]
    runner = StrategyRunner()

    intents = _opening_cycle(runner, [*variants, peer], snapshots, now)
    assert [intent.symbol for intent in intents] == [peer.symbol]
    intent, = intents
    assert intent.setup_metadata["focus_position"] == 1

    # An ambiguous scan must leave the next unambiguous scan free to establish the range.
    retry, = _opening_cycle(runner, [original], snapshots, now)
    assert retry.symbol == original.symbol and retry.stop_loss_price == 10.10


def test_opening_focus_can_reuse_a_previously_frozen_range_alongside_a_revision(measured_opening):
    rows, snapshots, now = _opening_universe(measured_opening, 1)
    original, = rows
    bars = original.history.bars
    touched = replace(bars[-1], high=10.30, close=10.30)
    before_break = replace(original, history=replace(original.history, bars=(*bars[:-1], touched)))
    revised = replace(original, history=replace(
        original.history, bars=(replace(bars[0], low=10.09), *bars[1:]),
    ))
    runner = StrategyRunner()

    assert _opening_cycle(runner, [before_break], snapshots, now) == []
    intent, = _opening_cycle(runner, [revised, original], snapshots, now)
    assert intent.stop_loss_price == 10.10


@pytest.mark.parametrize("revised_first", [False, True])
def test_opening_conflicting_targets_leave_focus_order_and_retry_intact(measured_opening, revised_first):
    rows, snapshots, now = _opening_universe(measured_opening, 6)
    original = rows[0]
    revised = replace(original, target_r=original.target_r + 1)
    variants = [revised, original] if revised_first else [original, revised]
    runner = StrategyRunner()

    intents = _opening_cycle(runner, [*variants, *rows[1:]], snapshots, now)
    assert [intent.symbol for intent in intents] == [row.symbol for row in rows[1:5]]
    assert [intent.setup_metadata["focus_position"] for intent in intents] == [2, 3, 4, 5]

    retry, = _opening_cycle(runner, [original], snapshots, now)
    quote = snapshots[original.symbol]
    assert retry.take_profit_price == pytest.approx(quote.ask + original.target_r * (quote.ask - 10.10))
    assert _opening_cycle(runner, [original], snapshots, now) == []


@pytest.mark.parametrize("expansion_first", [False, True])
def test_distinct_opening_setups_keep_first_qualified_precedence(measured_opening, expansion_first):
    original, quote, now = measured_opening
    bars = original.history.bars
    breakout = replace(bars[-1], high=10.54, low=10.23, close=10.48)
    original = replace(original, history=replace(original.history, bars=(*bars[:-1], breakout)))
    expansion = OpeningDriveExpansionReplayCandidate(
        original.candidate, original.history, original.target_r, original.maximum_hold,
    )
    watchlist = [expansion, original] if expansion_first else [original, expansion]
    intent, = _opening_cycle(StrategyRunner(), watchlist, {original.symbol: quote}, now)
    assert intent.pattern_name == ("Opening Drive Expansion" if expansion_first else "Opening Range Breakout")
