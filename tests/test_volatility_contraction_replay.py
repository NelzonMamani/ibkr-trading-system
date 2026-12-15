from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.core.engines.trigger_engine import TriggerEngine
from src.core.position_lifecycle_engine import LifecycleIntent, PositionLifecycle, PositionLifecycleEngine, PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayEntryFill, SimReplayExitBar
from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
from src.risk.risk_engine import RiskEngine
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.volatility_contraction_breakout.strategy import (
    VolatilityBullFlagReplayCandidate,
    VolatilityContractionReplayCandidate,
    VolatilityInsideBarReplayCandidate,
    VolatilityTightFlagReplayCandidate,
)
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening


@pytest.fixture
def measured_coil(measured_opening, monkeypatch):
    opening, quote, _ = measured_opening
    configure_measured_replay(monkeypatch, "volatility_contraction_breakout")
    start = opening.history.bars[0].timestamp
    reference = [Candle(10.35, 10.80, 10.00, 10.38, 1000, start + timedelta(minutes=index)) for index in range(3)]
    coil = [Candle(10.30, 10.44, 10.09, 10.36, 1000, start + timedelta(minutes=index)) for index in range(3, 9)]
    breakout = Candle(10.40, 10.53, 10.39, 10.51, 1600, start + timedelta(minutes=9))
    now = breakout.timestamp + timedelta(minutes=1, seconds=2)
    history = replace(opening.history, bars=tuple(reference + coil + [breakout]),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    quote = replace(quote, last=10.51, bid=10.50, ask=10.52, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    replay = VolatilityContractionReplayCandidate(
        opening.candidate, history, 1.5, timedelta(minutes=5), reference_bars=3, maximum_compression_ratio=0.50,
    )
    return replay, opening, quote, now


def _dispatch(runner, replay, quote, now, *, mode=RunMode.SIM):
    return runner.process(strategy_key="volatility_contraction_breakout", watchlist=[replay],
                          snapshots={replay.symbol: quote}, session_label="RTH",
                          timestamp_utc=now.isoformat(), mode=mode, session_phase="RTH_OPEN")


def _coil_peer(replay, quote):
    identity = replace(replay.history.contract_identity, symbol="PEER", con_id=replay.candidate.con_id + 1)
    peer = replace(
        replay,
        candidate=replace(replay.candidate, symbol=identity.symbol, con_id=identity.con_id),
        history=replace(replay.history, contract_identity=identity, dispatched_contract_identity=identity),
    )
    return peer, replace(quote, symbol=identity.symbol, con_id=identity.con_id)


@pytest.mark.parametrize("revised_first", [False, True])
def test_conflicting_coil_stops_leave_contract_available_for_later_scan(measured_coil, revised_first):
    replay, _, quote, now = measured_coil
    bars = replay.history.bars
    revised_bars = (*bars[:3], *(replace(bar, low=10.08) for bar in bars[3:-1]), bars[-1])
    revised = replace(replay, history=replace(replay.history, bars=revised_bars))
    variants = [revised, replay] if revised_first else [replay, revised]
    peer, peer_quote = _coil_peer(replay, quote)

    runner = StrategyRunner()
    intent, = runner.process(
        strategy_key="volatility_contraction_breakout", watchlist=[*variants, peer],
        snapshots={replay.symbol: quote, peer.symbol: peer_quote}, session_label="RTH",
        timestamp_utc=now.isoformat(), mode=RunMode.SIM, session_phase="RTH_OPEN",
    )
    assert intent.symbol == peer.symbol
    assert intent.stop_loss_price == 10.09

    intent, = _dispatch(runner, replay, quote, now)
    assert intent.symbol == replay.symbol
    assert intent.stop_loss_price == 10.09
    assert _dispatch(runner, replay, quote, now) == []


def test_agreeing_coil_proposals_preserve_first_qualified_contract(measured_coil):
    replay, _, quote, now = measured_coil
    rejected = replace(replay, maximum_compression_ratio=0)
    peer, peer_quote = _coil_peer(replay, quote)

    runner = StrategyRunner()
    intent, = runner.process(
        strategy_key="volatility_contraction_breakout", watchlist=[rejected, peer, replay, peer],
        snapshots={replay.symbol: quote, peer.symbol: peer_quote}, session_label="RTH",
        timestamp_utc=now.isoformat(), mode=RunMode.SIM, session_phase="RTH_OPEN",
    )
    assert intent.symbol == peer.symbol
    assert _dispatch(runner, peer, peer_quote, now) == []
    assert _dispatch(runner, replay, quote, now)


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_measured_coil_is_sim_only(measured_coil, mode):
    replay, _, quote, now = measured_coil
    assert _dispatch(StrategyRunner(), replay, quote, now, mode=mode) == []


def test_foreign_replay_cannot_fall_back_to_coil_proxy(measured_coil):
    _, opening, quote, now = measured_coil
    assert _dispatch(StrategyRunner(), opening, quote, now) == []


@pytest.mark.parametrize("invalid_pct", [-0.01, "-200", 0, 2.01])
def test_contraction_proxy_refuses_values_outside_positive_magnitude_range(measured_coil, invalid_pct):
    _, _, _, now = measured_coil
    signal = {"breakout_triggered": True, "breakout_volume_ratio": 1.5}
    intents = StrategyRunner().process(
        strategy_key="volatility_contraction_breakout",
        watchlist=[
            {"symbol": "BAD", "contraction_pct": invalid_pct, **signal},
            {"symbol": "QUALIFIED", "contraction_pct": 2.0, **signal},
        ],
        snapshots={}, session_label="RTH", timestamp_utc=now.isoformat(),
        mode=RunMode.SIM, session_phase="RTH_OPEN",
    )
    intent, = intents
    assert intent.symbol == "QUALIFIED" and intent.synthetic


@pytest.mark.parametrize("fault", ["no_compression", "wrong_units", "expanding_coil", "wick_only", "weak_break",
                                  "invalidated", "old_trade", "replayed_old_break", "wrong_history", "gap"])
def test_coil_refuses_contaminated_or_unconfirmed_breaks(measured_coil, fault):
    replay, _, quote, now = measured_coil
    bars = list(replay.history.bars)
    if fault == "no_compression":
        bars[:3] = [replace(bar, high=10.44, low=10.09) for bar in bars[:3]]
    if fault == "wrong_units":
        replay = replace(replay, maximum_compression_ratio=50)
    if fault == "expanding_coil":
        bars[-2] = replace(bars[-2], high=10.46)
    if fault == "wick_only":
        bars[-1] = replace(bars[-1], close=10.44)
    if fault == "weak_break":
        bars[-1] = replace(bars[-1], volume=1000)
    if fault == "invalidated":
        bars[-1] = replace(bars[-1], low=10.09)
    if fault == "old_trade":
        quote = replace(quote, market_timestamp_utc=bars[-1].timestamp + timedelta(seconds=59))
    if fault == "replayed_old_break":
        now += timedelta(minutes=1)
        quote = replace(quote, asof_utc=now, market_timestamp_utc=now - timedelta(seconds=1))
    if fault == "wrong_history":
        identity = replace(replay.history.contract_identity, con_id=replay.candidate.con_id + 1)
        replay = replace(replay, history=replace(replay.history, dispatched_contract_identity=identity))
    if fault == "gap":
        del bars[1]
    replay = replace(replay, history=replace(replay.history, bars=tuple(bars)))
    assert _dispatch(StrategyRunner(), replay, quote, now) == []


@pytest.mark.parametrize("requested_quantity", [1, 4])
def test_coil_replays_a_protected_fill_and_loss_of_expansion(measured_coil, requested_quantity):
    replay, _, quote, now = measured_coil
    runner = StrategyRunner()
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.synthetic and intent.setup_family_id == "SF_VOLATILITY_CONTRACTION"
    assert intent.trigger_id == "XL_RANGE_BREAK"
    assert intent.stop_loss_price == intent.invalidation_level == 10.09
    assert intent.take_profit_price == pytest.approx(11.165)
    assert intent.setup_metadata["reference_mean_range"] == pytest.approx(0.80)
    assert intent.setup_metadata["coil_mean_range"] == pytest.approx(0.35)
    assert intent.setup_metadata["compression_ratio"] == pytest.approx(0.4375)
    assert _dispatch(runner, replay, quote, now) == []

    risk = RiskEngine()
    ordinary = risk.evaluate_trade_intent(intent)
    assessment = risk.assess_simulated_trade_intent(intent, assessed_at=now)
    assert not ordinary.allowed and ordinary.execution_blocked
    assert assessment.qualified and assessment.max_simulated_quantity >= requested_quantity
    positions = PositionLifecycleEngine()
    position = PositionLifecycle(symbol=intent.symbol, trader_type=intent.trader_type)
    assert positions.apply_intent(
        position, LifecycleIntent.OPEN, run_mode=RunMode.SIM, requested_quantity=requested_quantity,
        strategy_owner=intent.strategy_name, reason="Measured P13 replay",
        stop_loss_price=intent.stop_loss_price, risk_approved=assessment.qualified,
    ).accepted
    filled = position.current_size
    assert filled == (1 if requested_quantity == 1 else 2)
    post_fill = PostFillLifecycleEngine(run_mode="SIM")
    protected = post_fill.activate_trade_management_after_fill(
        trade_id=intent.decision_id, symbol=intent.symbol, side=intent.direction, strategy_id=intent.strategy_name,
        intended_qty=requested_quantity, filled_qty=filled, avg_fill_price=quote.ask, preserve_selected_protection=True,
        stop_loss_price=intent.stop_loss_price, take_profit_price=intent.take_profit_price,
    )
    assert protected["success"]
    stop = protected["installed_stop_metadata"]
    assert stop["quantity"] == filled and stop["trigger_price"] == 10.09 and stop["broker_order_id"] is None

    bar = Candle(10.50, 10.55, 10.30, 10.40, 1200, now + timedelta(minutes=1))
    strategy = runner.strategies[0]
    assert strategy.replay_exit_reason(intent, bar=bar, assessed_at=bar.timestamp, filled_at=now) is None
    exit_at = bar.timestamp + timedelta(minutes=1)
    reason = strategy.replay_exit_reason(intent, bar=bar, assessed_at=exit_at, filled_at=now)
    assert reason == "REPLAY_COIL_BREAK_FAILED"
    assert post_fill.record_exit_fill(trade_id=intent.decision_id, fill_price=bar.close,
                                      fill_time=exit_at.isoformat(), actual_qty=filled, reason=reason)["success"]
    assert post_fill.get_trade(intent.decision_id).filled_qty == 0
    assert positions.apply_intent(position, LifecycleIntent.FULL_EXIT, run_mode=RunMode.SIM,
                                  requested_quantity=filled, reason=reason).accepted
    assert position.state == PositionState.CLOSED and position.current_size == 0


@pytest.fixture
def measured_inside_bars(measured_coil):
    replay, _, quote, now = measured_coil
    data = (
        (10.34, 10.60, 10.00, 10.40, 1000),
        (10.40, 10.55, 10.06, 10.35, 1000),
        (10.35, 10.49, 10.10, 10.38, 1000),
        (10.38, 10.45, 10.14, 10.34, 1000),
        (10.34, 10.42, 10.20, 10.36, 1000),
        (10.36, 10.39, 10.25, 10.35, 1000),
        (10.35, 10.70, 10.34, 10.68, 1600),
    )
    bars = (*replay.history.bars[:3], *(
        Candle(*values, old.timestamp) for values, old in zip(data, replay.history.bars[3:])
    ))
    entry = VolatilityInsideBarReplayCandidate(
        replay.candidate, replace(replay.history, bars=bars), replay.target_r, replay.maximum_hold,
        replay.reference_bars, replay.maximum_compression_ratio,
    )
    return entry, replace(quote, last=10.68, bid=10.67, ask=10.69), now


def test_inside_bar_sequence_breaks_the_frozen_mother_range_and_replays_its_exit(measured_inside_bars):
    entry, quote, now = measured_inside_bars
    runner = StrategyRunner()
    intent, = _dispatch(runner, entry, quote, now)
    assert intent.synthetic and (intent.setup_family_id, intent.trigger_id) == (
        "SF_VOLATILITY_CONTRACTION", "XL_RANGE_BREAK",
    )
    assert intent.setup_metadata["replay_pattern_id"] == "MCP_INSIDE_BAR_SEQUENCE"
    assert intent.setup_metadata["inside_bar_count"] == 5
    assert intent.setup_metadata["coil_resistance"] == 10.60
    assert intent.setup_metadata["compression_ratio"] == pytest.approx(0.3875)
    assert intent.stop_loss_price == intent.invalidation_level == 10.00
    assert not _dispatch(runner, entry, quote, now)
    rectangle = VolatilityContractionReplayCandidate(
        entry.candidate, entry.history, entry.target_r, entry.maximum_hold,
        entry.reference_bars, entry.maximum_compression_ratio,
    )
    assert not _dispatch(StrategyRunner(), rectangle, quote, now)

    decision_id = intent.decision_id
    contract_id = entry.candidate.con_id
    signal = SimMarketCycle(now, "RTH", "RTH_OPEN", (entry,), {entry.symbol: quote})
    fill = SimMarketCycle(
        now + timedelta(minutes=1), "RTH", "RTH_OPEN",
        later_entry_fills={decision_id: SimReplayEntryFill(contract_id, 2, quote.ask)},
    )
    bar = Candle(10.64, 10.66, 10.50, 10.58, 900, now + timedelta(minutes=2))
    exit_cycle = SimMarketCycle(
        bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
        exit_bars={decision_id: SimReplayExitBar(contract_id, bar)},
    )
    trade, = ReplayEngine().replay_market_cycles(
        strategy_key="volatility_contraction_breakout", cycles=(signal, fill, exit_cycle), requested_quantity=4,
    )
    assert trade.state == PositionState.CLOSED and trade.remaining == trade.working_protection == 0
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.exit_reason == "REPLAY_COIL_BREAK_FAILED"


@pytest.mark.parametrize("index, changes", [
    (-3, {"high": 10.46}),  # Inside the mother’s range but outside the immediate parent.
    (-2, {"high": 10.42, "low": 10.20}),  # Inside with unchanged width.
    (-1, {"close": 10.60}),  # Wick above resistance without a confirming close.
    (-1, {"low": 10.00}),
    (-1, {"volume": 1000}),
])
def test_inside_bar_sequence_requires_nested_compression_and_confirmation(measured_inside_bars, index, changes):
    entry, quote, now = measured_inside_bars
    bars = list(entry.history.bars)
    bars[index] = replace(bars[index], **changes)
    bad = replace(entry, history=replace(entry.history, bars=tuple(bars)))
    runner = StrategyRunner()
    assert not _dispatch(runner, bad, quote, now)
    assert len(_dispatch(runner, entry, quote, now)) == 1


def test_inside_bar_sequence_cannot_trade_under_its_mother_high(measured_inside_bars):
    entry, quote, now = measured_inside_bars
    inside_quote = replace(quote, bid=10.59, last=10.60, ask=10.61)
    assert not _dispatch(StrategyRunner(), entry, inside_quote, now)


def test_inside_bar_sequence_requires_the_canonical_range_trigger(measured_inside_bars, monkeypatch):
    entry, quote, now = measured_inside_bars
    dispatch = TriggerEngine.evaluate_triggers
    checked = []
    veto = True

    def observe(engine, **inputs):
        setup, = inputs["setups"]
        result, = dispatch(engine, **inputs)
        checked.append((setup, result))
        return [{**result, "trigger_ready_now": False}] if veto else [result]

    monkeypatch.setattr(TriggerEngine, "evaluate_triggers", observe)
    runner = StrategyRunner()
    assert not _dispatch(runner, entry, quote, now)
    (setup, result), = checked
    mother = entry.history.bars[3]
    assert setup["setup_family_id"] == "RANGE_BREAK"
    assert setup["trigger_level"] == result["trigger_price_reference"] == mother.high
    assert setup["invalidation_level"] == result["invalidation_price_reference"] == mother.low
    assert result["trigger_ready_now"] and result["trigger_type"] == "BREAKOUT_HIGH"
    assert result["execution_stream"]["volume_baseline_candle_count"] == 5
    assert result["execution_stream"]["volume_baseline_start"] == entry.history.bars[4].timestamp.isoformat()
    veto = False
    intent, = _dispatch(runner, entry, quote, now)
    assert intent.trigger_id == "XL_RANGE_BREAK" and intent.stop_loss_price == mother.low


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_inside_bar_sequence_is_sim_only(measured_inside_bars, mode):
    entry, quote, now = measured_inside_bars
    assert not _dispatch(StrategyRunner(), entry, quote, now, mode=mode)


@pytest.fixture
def measured_tight_flag(measured_coil):
    coil, _, quote, _ = measured_coil
    start = coil.history.bars[0].timestamp
    rows = [
        (10.00, 10.20, 9.99, 10.18, 1300),
        (10.18, 10.45, 10.16, 10.42, 1600),
        (10.42, 10.80, 10.40, 10.76, 2000),
        (10.76, 10.79, 10.68, 10.72, 1200),
        (10.72, 10.75, 10.66, 10.70, 980),
        (10.70, 10.73, 10.64, 10.68, 900),
        (10.68, 10.71, 10.63, 10.69, 860),
        (10.69, 10.72, 10.65, 10.70, 840),
        (10.70, 10.90, 10.69, 10.88, 2100),
    ]
    bars = tuple(Candle(*row, start + timedelta(minutes=index)) for index, row in enumerate(rows))
    now = bars[-1].timestamp + timedelta(minutes=1, seconds=2)
    history = replace(coil.history, bars=bars, completed_at_utc=now.isoformat(),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat())
    quote = replace(quote, last=10.88, bid=10.87, ask=10.89, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    entry = VolatilityTightFlagReplayCandidate(
        coil.candidate, history, coil.target_r, coil.maximum_hold, coil.reference_bars, coil.maximum_compression_ratio,
    )
    return entry, quote, now


def test_tight_flag_creates_only_one_owned_entry_and_flattens_on_lost_resistance(measured_tight_flag):
    entry, quote, now = measured_tight_flag
    runner = StrategyRunner()
    intent, = _dispatch(runner, entry, quote, now)
    assert (intent.setup_family_id, intent.trigger_id) == ("SF_TIGHT_FLAG", "XL_FLAG_BREAK")
    assert intent.setup_metadata["flag_resistance"] == 10.79
    assert intent.stop_loss_price == intent.invalidation_level == 10.63
    assert not _dispatch(runner, entry, quote, now)

    decision_id = intent.decision_id
    key = entry.candidate.con_id
    setup = SimMarketCycle(now, "RTH", "RTH_OPEN", (entry,), {entry.symbol: quote})
    fill = SimMarketCycle(now + timedelta(minutes=1), "RTH", "RTH_OPEN",
                          later_entry_fills={decision_id: SimReplayEntryFill(key, 2, quote.ask)})
    bar = Candle(10.85, 10.88, 10.71, 10.75, 900, now + timedelta(minutes=2))
    exit_cycle = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
                                exit_bars={decision_id: SimReplayExitBar(key, bar)})
    trade, = ReplayEngine().replay_market_cycles(
        strategy_key="volatility_contraction_breakout", cycles=(setup, fill, exit_cycle), requested_quantity=4,
    )
    assert trade.state == PositionState.CLOSED and trade.remaining == 0
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.exit_reason == "REPLAY_TIGHT_FLAG_FAILED"


def test_contraction_only_is_ineligible_for_tight_flag_template(measured_coil, measured_tight_flag):
    coil, _, quote, now = measured_coil
    tight, _, _ = measured_tight_flag
    assert _dispatch(StrategyRunner(), coil, quote, now)[0].setup_family_id == "SF_VOLATILITY_CONTRACTION"
    assert not _dispatch(StrategyRunner(), replace(tight, history=coil.history), quote, now)


@pytest.mark.parametrize("fault", ["weak_break", "wick_only", "flag_low_lost", "quote_inside", "stale_trade"])
def test_tight_flag_refuses_unqualified_breakout_evidence(measured_tight_flag, fault):
    entry, quote, now = measured_tight_flag
    bar = entry.history.bars[-1]
    if fault == "weak_break":
        bar = replace(bar, volume=200)
    if fault == "wick_only":
        bar = replace(bar, close=10.79)
    if fault == "flag_low_lost":
        bar = replace(bar, low=10.63)
    if fault == "quote_inside":
        quote = replace(quote, last=10.78, bid=10.77, ask=10.79)
    if fault == "stale_trade":
        quote = replace(quote, market_timestamp_utc=bar.timestamp + timedelta(seconds=59))
    entry = replace(entry, history=replace(entry.history, bars=(*entry.history.bars[:-1], bar)))
    assert not _dispatch(StrategyRunner(), entry, quote, now)


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_tight_flag_is_sim_only(measured_tight_flag, mode):
    entry, quote, now = measured_tight_flag
    assert not _dispatch(StrategyRunner(), entry, quote, now, mode=mode)


@pytest.fixture
def measured_bull_flag(measured_tight_flag):
    tight, quote, now = measured_tight_flag
    bars = list(tight.history.bars)
    bars[5] = replace(bars[5], low=10.47)
    bars[6] = replace(bars[6], low=10.54)
    history = replace(tight.history, bars=tuple(bars))
    bull = VolatilityBullFlagReplayCandidate(
        tight.candidate, history, tight.target_r, tight.maximum_hold, tight.reference_bars,
        tight.maximum_compression_ratio,
    )
    return bull, replace(tight, history=history), quote, now


def test_bull_flag_can_break_a_valid_flag_that_exceeds_the_tight_width(measured_bull_flag):
    bull, tight, quote, now = measured_bull_flag
    assert not _dispatch(StrategyRunner(), tight, quote, now)
    intent, = _dispatch(StrategyRunner(), bull, quote, now)
    assert (intent.setup_family_id, intent.trigger_id) == ("SF_BULL_FLAG", "XL_FLAG_BREAK")
    assert intent.stop_loss_price == intent.invalidation_level == 10.47
    assert intent.setup_metadata["flag_resistance"] == 10.79

    key = intent.decision_id
    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (bull,), {bull.symbol: quote}, {key: 2})
    bar = Candle(10.85, 10.88, 10.71, 10.75, 900, now + timedelta(minutes=1))
    closing = SimMarketCycle(
        bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
        exit_bars={key: SimReplayExitBar(bull.candidate.con_id, bar)},
    )
    owned, = ReplayEngine().replay_market_cycles(
        strategy_key="volatility_contraction_breakout", cycles=(entry,), requested_quantity=4,
    )
    assert owned.state == PositionState.PARTIALLY_FILLED
    assert owned.entry_filled == owned.initial_protection == owned.working_protection == 2
    closed, = ReplayEngine().replay_market_cycles(
        strategy_key="volatility_contraction_breakout", cycles=(entry, closing), requested_quantity=4,
    )
    assert closed.state == PositionState.CLOSED and closed.remaining == closed.working_protection == 0
    assert closed.exit_reason == "REPLAY_BULL_FLAG_FAILED"


@pytest.mark.parametrize("fault", ["weak_impulse", "widening_flag", "low_volume", "foreign_quote", "at_resistance"])
def test_bull_flag_refuses_unqualified_formation_or_breakout(measured_bull_flag, fault):
    bull, _, quote, now = measured_bull_flag
    bars = list(bull.history.bars)
    if fault == "weak_impulse":
        bars[1] = replace(bars[1], open=10.44)
    elif fault == "widening_flag":
        bars[7] = replace(bars[7], low=10.53)
    elif fault == "low_volume":
        bars[-1] = replace(bars[-1], volume=200)
    elif fault == "foreign_quote":
        quote = replace(quote, con_id=bull.candidate.con_id + 1)
    else:
        quote = replace(quote, last=10.80, bid=10.79, ask=10.81)
    bull = replace(bull, history=replace(bull.history, bars=tuple(bars)))
    assert not _dispatch(StrategyRunner(), bull, quote, now)


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_bull_flag_is_sim_only(measured_bull_flag, mode):
    bull, _, quote, now = measured_bull_flag
    assert not _dispatch(StrategyRunner(), bull, quote, now, mode=mode)


@pytest.mark.parametrize("fault", ["history_error", "noninteger_dispatched_contract", "noninteger_format"])
def test_bull_flag_requires_typed_successful_history(measured_bull_flag, fault):
    bull, _, quote, now = measured_bull_flag
    history = bull.history
    if fault == "history_error":
        malformed = replace(history, error_code=162)
    elif fault == "noninteger_dispatched_contract":
        dispatched = replace(history.dispatched_contract_identity, con_id=float(bull.candidate.con_id))
        malformed = replace(history, dispatched_contract_identity=dispatched)
    else:
        malformed = replace(history, request_spec=replace(history.request_spec, format_date=2.0))

    runner = StrategyRunner()
    assert not _dispatch(runner, replace(bull, history=malformed), quote, now)
    intent, = _dispatch(runner, bull, quote, now)
    assert intent.trigger_id == "XL_FLAG_BREAK" and intent.stop_loss_price == 10.47


@pytest.mark.parametrize("fault", [None, "no_test", "no_recovery", "broken_floor", "quiet_recovery", "no_initial_break"])
def test_flag_reclaim_requires_three_separate_completed_bars(measured_bull_flag, fault):
    from src.strategies.volatility_contraction_breakout.strategy import VolatilityFlagReclaimReplayCandidate

    original, _, quote, now = measured_bull_flag
    bars = list(original.history.bars)
    if fault == "no_initial_break":
        bars[-1] = replace(bars[-1], high=10.78, close=10.75)
    test = Candle(10.88, 10.89, 10.76, 10.78, 900, bars[-1].timestamp + timedelta(minutes=1))
    recovery = Candle(10.78, 10.95, 10.77, 10.93, 1500, test.timestamp + timedelta(minutes=1))
    if fault == "no_test":
        test = replace(test, low=10.81, close=10.83)
    elif fault == "no_recovery":
        recovery = replace(recovery, close=10.85)
    elif fault == "broken_floor":
        recovery = replace(recovery, low=10.74)
    elif fault == "quiet_recovery":
        recovery = replace(recovery, volume=850)
    now += timedelta(minutes=2)
    history = replace(original.history, bars=tuple([*bars, test, recovery]), completed_at_utc=now.isoformat(),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat())
    quote = replace(quote, last=10.93, bid=10.92, ask=10.94, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    entry = VolatilityFlagReclaimReplayCandidate(original.candidate, history, original.target_r,
                                                 original.maximum_hold, original.reference_bars,
                                                 original.maximum_compression_ratio)
    intents = _dispatch(StrategyRunner(), entry, quote, now)
    if fault:
        assert not intents
        return
    intent, = intents
    assert (intent.setup_family_id, intent.trigger_id) == ("SF_BULL_FLAG", "XL_FLAG_RECLAIM")
    assert intent.stop_loss_price == test.low
    assert intent.setup_metadata["flag_resistance"] == 10.79
    key = intent.decision_id
    setup = SimMarketCycle(now, "RTH", "RTH_OPEN", (entry,), {entry.symbol: quote}, {key: 2})
    bar = Candle(10.82, 10.83, 10.77, 10.78, 800, now + timedelta(minutes=1))
    exit_cycle = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
                                exit_bars={key: SimReplayExitBar(entry.candidate.con_id, bar)})
    trade, = ReplayEngine().replay_market_cycles(strategy_key="volatility_contraction_breakout",
                                                 cycles=(setup, exit_cycle), requested_quantity=4)
    assert trade.state == PositionState.CLOSED and trade.exit_reason == "REPLAY_FLAG_RECLAIM_FAILED"
