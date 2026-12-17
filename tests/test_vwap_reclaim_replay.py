from dataclasses import replace
from datetime import datetime, timedelta, tzinfo

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import LifecycleIntent, PositionLifecycle, PositionLifecycleEngine, PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
from src.risk.risk_engine import RiskEngine
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.vwap_reclaim.strategy import (
    VwapReclaimHoldReplayCandidate, VwapReclaimReplayCandidate, VwapReclaimRetestReplayCandidate,
)
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening


@pytest.fixture
def measured_reclaim(measured_opening, monkeypatch):
    opening, quote, _ = measured_opening
    configure_measured_replay(monkeypatch, "vwap_reclaim")
    start = opening.history.bars[0].timestamp
    bars = (
        Candle(10.35, 10.40, 10.30, 10.38, 1000, start),
        Candle(10.36, 10.37, 10.20, 10.22, 1000, start + timedelta(minutes=1)),
        Candle(10.25, 10.45, 10.23, 10.40, 2000, start + timedelta(minutes=2)),
    )
    now = start + timedelta(minutes=3, seconds=2)
    history = replace(opening.history, bars=bars,
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    quote = replace(quote, asof_utc=now, market_timestamp_utc=now - timedelta(seconds=1))
    return VwapReclaimReplayCandidate(opening.candidate, history, 2.0, timedelta(minutes=5)), quote, now


def _dispatch(runner, entry, quote, now, *, mode=RunMode.SIM):
    return runner.process(strategy_key="vwap_reclaim", watchlist=[entry], snapshots={entry.symbol: quote},
                          session_label="RTH", timestamp_utc=now.isoformat(),
                          mode=mode, session_phase="RTH_OPEN")


@pytest.mark.parametrize("quantity", [1, 4])
def test_vwap_reclaim_runner_replays_risk_owned_fill_protection_and_exit(measured_reclaim, quantity):
    replay, quote, now = measured_reclaim
    runner = StrategyRunner()
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.synthetic and intent.setup_family_id == "SF_VWAP_RECLAIM"
    assert intent.trigger_id == "XL_VWAP_RECLAIM" and intent.stop_loss_price == 10.20
    assert intent.setup_metadata["vwap"] == pytest.approx(10.311667)
    assert intent.take_profit_price == pytest.approx(10.83)
    assert not _dispatch(runner, replay, quote, now)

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
        reason="Measured P06 replay", risk_approved=decision.qualified,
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
    assert stop["quantity"] == filled and stop["trigger_price"] == 10.20
    assert stop["broker_order_id"] is None

    bar = Candle(10.38, 10.41, 10.25, 10.28, 1300, now + timedelta(minutes=1))
    assessed = bar.timestamp + timedelta(minutes=1)
    strategy = runner.strategies[0]
    assert strategy.replay_exit_reason(intent, bar=bar, assessed_at=bar.timestamp, filled_at=now) is None
    reason = strategy.replay_exit_reason(intent, bar=bar, assessed_at=assessed, filled_at=now)
    assert reason == "REPLAY_VWAP_LOSS"
    assert management.record_exit_fill(trade_id=intent.decision_id, fill_price=bar.close,
                                       fill_time=assessed.isoformat(), actual_qty=filled, reason=reason)["success"]
    assert management.get_trade(intent.decision_id).filled_qty == 0
    assert positions.apply_intent(position, LifecycleIntent.FULL_EXIT, run_mode=RunMode.SIM,
                                  requested_quantity=filled, reason=reason).accepted
    assert position.state == PositionState.CLOSED and position.current_size == 0


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_vwap_reclaim_measured_evidence_stays_in_sim(measured_reclaim, mode):
    entry, quote, now = measured_reclaim
    assert not _dispatch(StrategyRunner(), entry, quote, now, mode=mode)


@pytest.mark.parametrize("contradiction", [
    pytest.param({"error_code": 162}, id="historical-request-error"),
    pytest.param({"partial_count": 2}, id="partial-bars"),
    pytest.param({"partial_count": False}, id="noninteger-partial-count"),
])
def test_completed_history_cannot_also_report_request_failure(measured_reclaim, contradiction):
    replay, quote, now = measured_reclaim
    invalid = replace(replay, history=replace(replay.history, **contradiction))
    runner = StrategyRunner()

    assert _dispatch(runner, invalid, quote, now) == []
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.trigger_id == "XL_VWAP_RECLAIM" and intent.synthetic


@pytest.mark.parametrize(("change", "accepted"), [
    ({"use_rth": 0}, True), ({"use_rth": 1}, True),
    ({"use_rth": True}, False), ({"use_rth": 2}, False),
    ({"chart_options_empty": False}, False), ({"chart_options_empty": 1}, False),
    ({"duration_str": ""}, False), ({"end_date_time": None}, False),
])
def test_measured_reclaim_requires_valid_completed_history_request_parameters(measured_reclaim, change, accepted):
    replay, quote, now = measured_reclaim
    spec = replace(replay.history.request_spec, **change)
    entry = replace(replay, history=replace(replay.history, request_spec=spec))
    runner = StrategyRunner()

    assert bool(_dispatch(runner, entry, quote, now)) is accepted
    if not accepted:
        assert _dispatch(runner, replay, quote, now)[0].trigger_id == "XL_VWAP_RECLAIM"


@pytest.mark.parametrize("field", ["reference_price", "rvol", "target_r", "ask"])
def test_out_of_range_measurement_is_refused_before_consuming_the_replay(measured_reclaim, field):
    replay, quote, now = measured_reclaim
    runner = StrategyRunner()
    oversized = 10**400
    invalid_replay, invalid_quote = replay, quote
    if field in {"reference_price", "rvol"}:
        invalid_replay = replace(replay, candidate=replace(replay.candidate, **{field: oversized}))
    elif field == "target_r":
        invalid_replay = replace(replay, target_r=oversized)
    else:
        invalid_quote = replace(quote, ask=oversized)

    assert not _dispatch(runner, invalid_replay, invalid_quote, now)
    assert len(_dispatch(runner, replay, quote, now)) == 1


@pytest.mark.parametrize("fault", ["no_reclaim", "missing_anchor", "forming", "volume", "stale", "foreign",
                                  "unconfirmed_quote", "misordered_history"])
def test_vwap_reclaim_refuses_bad_evidence_without_scaffold_fallback(measured_reclaim, fault):
    entry, quote, now = measured_reclaim
    first, sweep, reclaim = entry.history.bars
    if fault == "no_reclaim":
        reclaim = replace(reclaim, close=10.31)
    if fault == "missing_anchor":
        first = replace(first, timestamp=first.timestamp - timedelta(minutes=1))
    if fault == "forming":
        reclaim = replace(reclaim, timestamp=now)
    if fault == "volume":
        reclaim = replace(reclaim, volume=100)
    if fault == "stale":
        quote = replace(quote, market_timestamp_utc=now - timedelta(minutes=5))
    if fault == "foreign":
        quote = replace(quote, con_id=entry.candidate.con_id + 1)
    if fault == "unconfirmed_quote":
        quote = replace(quote, snapshot_complete="false")
    if fault == "misordered_history":
        entry = replace(entry, history=replace(entry.history,
                                               request_dispatched_at_utc=(now + timedelta(seconds=1)).isoformat()))
    entry = replace(entry, history=replace(entry.history, bars=(first, sweep, reclaim)))
    assert not _dispatch(StrategyRunner(), entry, quote, now)


def test_a_measured_p05_candidate_cannot_fall_back_to_p06_symbol_proxy(measured_opening, monkeypatch):
    opening, quote, now = measured_opening
    configure_measured_replay(monkeypatch, "vwap_reclaim")
    assert not _dispatch(StrategyRunner(), opening, quote, now)


@pytest.mark.parametrize("symbol", [123, True, ["NVDA"], " "], ids=["integer", "bool", "list", "blank"])
def test_p06_sim_proxy_skips_invalid_symbols_without_losing_the_next_row(monkeypatch, symbol):
    configure_measured_replay(monkeypatch, "vwap_reclaim")
    intents = StrategyRunner().process(
        strategy_key="vwap_reclaim", watchlist=[{"symbol": symbol}, {"symbol": "NVDA"}], snapshots={},
        session_label="RTH", timestamp_utc="2026-11-13T14:38:00+00:00",
        mode=RunMode.SIM, session_phase="RTH_OPEN",
    )
    assert [intent.symbol for intent in intents] == ["NVDA"]


@pytest.mark.parametrize("symbol", [123, True, ["TEST"], "  "], ids=["integer", "bool", "list", "blank"])
def test_measured_reclaim_refuses_invalid_symbol_without_losing_the_next_row(measured_reclaim, symbol):
    valid, quote, now = measured_reclaim
    identity = replace(valid.history.contract_identity, symbol=symbol)
    malformed = replace(
        valid, candidate=replace(valid.candidate, symbol=symbol),
        history=replace(valid.history, contract_identity=identity, dispatched_contract_identity=identity),
    )
    snapshots = {valid.symbol: quote}
    if not isinstance(symbol, list):
        snapshots[symbol] = replace(quote, symbol=symbol)
    result = StrategyRunner().process(
        strategy_key="vwap_reclaim", watchlist=[malformed, valid], snapshots=snapshots,
        session_label="RTH", timestamp_utc=now.isoformat(), mode=RunMode.SIM, session_phase="RTH_OPEN",
    )
    assert [intent.symbol for intent in result] == [valid.symbol]


class _UndefinedOffset(tzinfo):
    def utcoffset(self, dt):
        return None


@pytest.mark.parametrize("fault", ["candidate", "identity", "dispatch_identity", "request", "format", "end",
                                   "overflowing_volume", "undefined_timezone_offset"])
def test_measured_reclaim_rejects_malformed_receipts_and_preserves_next_row(measured_reclaim, fault):
    valid, quote, now = measured_reclaim
    history = valid.history
    candidate = valid.candidate
    if fault == "candidate":
        from types import SimpleNamespace
        candidate = SimpleNamespace(symbol=valid.symbol)
    elif fault == "identity":
        identity = {"symbol": valid.symbol, "con_id": candidate.con_id}
        history = replace(history, contract_identity=identity, dispatched_contract_identity=identity)
    elif fault == "dispatch_identity":
        history = replace(history, dispatched_contract_identity={"con_id": candidate.con_id})
    elif fault == "request":
        history = replace(history, request_spec={"bar_size_setting": "1 min", "what_to_show": "TRADES"})
    elif fault == "format":
        history = replace(history, request_spec=replace(history.request_spec, format_date=2.0))
    elif fault == "overflowing_volume":
        history = replace(history, bars=(replace(history.bars[0], volume=10 ** 400), *history.bars[1:]))
    elif fault == "undefined_timezone_offset":
        first = history.bars[0]
        first = replace(first, timestamp=first.timestamp.replace(tzinfo=_UndefinedOffset()))
        history = replace(history, bars=(first, *history.bars[1:]))
    else:
        history = replace(history, end_received="False")
    malformed = replace(valid, candidate=candidate, history=history)
    assert not _dispatch(StrategyRunner(), malformed, quote, now)
    returned = StrategyRunner().process(
        strategy_key="vwap_reclaim", watchlist=[malformed, valid], snapshots={valid.symbol: quote},
        session_label="RTH", timestamp_utc=now.isoformat(), mode=RunMode.SIM, session_phase="RTH_OPEN",
    )
    assert len(returned) == 1
    assert returned[0].trigger_id == "XL_VWAP_RECLAIM"


@pytest.mark.parametrize(("fault", "admitted"), [
    ("request_before_trade", False), ("request_started_late", False),
    ("field_received_late", False), ("malformed_field_receipts", False),
    ("matching_callback_boundaries", True),
])
def test_p06_replay_checks_optional_owned_quote_receipt_times(measured_reclaim, fault, admitted):
    replay, quote, now = measured_reclaim
    if fault == "request_before_trade":
        quote = replace(quote, request_completed_at_utc=now - timedelta(seconds=2))
    elif fault == "request_started_late":
        quote = replace(quote, request_started_at_utc=now + timedelta(seconds=1))
    elif fault == "field_received_late":
        quote = replace(quote, field_received_at_utc={"bid": now + timedelta(seconds=1)})
    elif fault == "malformed_field_receipts":
        quote = replace(quote, field_received_at_utc=["unverified"])
    else:
        quote = replace(
            quote, request_started_at_utc=now - timedelta(seconds=2), request_completed_at_utc=now,
            field_received_at_utc={"bid": now, "ask": now},
        )
    assert bool(_dispatch(StrategyRunner(), replay, quote, now)) is admitted


def test_p06_trade_must_follow_the_reclaim_bar_close(measured_reclaim):
    entry, quote, now = measured_reclaim
    bar_end = entry.history.bars[-1].timestamp + timedelta(minutes=1)
    for trade_time, accepted in (
        (bar_end - timedelta(microseconds=1), False), (bar_end, True),
    ):
        snapshot = replace(quote, market_timestamp_utc=trade_time)
        assert bool(_dispatch(StrategyRunner(), entry, snapshot, now)) is accepted


@pytest.mark.parametrize("alias", [1.0, True])
def test_p06_replay_requires_literal_integer_contract_on_dispatched_history(measured_reclaim, alias):
    entry, quote, now = measured_reclaim
    contract = replace(entry.history.contract_identity, con_id=1)
    malformed_contract = replace(contract, con_id=alias)
    valid = replace(entry, candidate=replace(entry.candidate, con_id=1),
                    history=replace(entry.history, contract_identity=contract,
                                    dispatched_contract_identity=contract))
    malformed = replace(valid, history=replace(valid.history, dispatched_contract_identity=malformed_contract))
    quote = replace(quote, con_id=1)
    assert not _dispatch(StrategyRunner(), malformed, quote, now)
    assert _dispatch(StrategyRunner(), valid, quote, now)[0].trigger_id == "XL_VWAP_RECLAIM"


@pytest.mark.parametrize("fault", ["flush_only_touches_vwap", "no_flush_trades", "ordinary_participation",
                                  "reclaim_no_longer_latest", "last_trade_precedes_reclaim_close"])
def test_vwap_reclaim_requires_current_dislocation_and_participation(measured_reclaim, fault):
    entry, quote, now = measured_reclaim
    first, flush, reclaim = entry.history.bars
    if fault == "flush_only_touches_vwap":
        first = replace(first, high=10.40, low=10.20, close=10.30)
        flush = replace(flush, high=10.40, low=10.20, close=10.30)
    if fault == "no_flush_trades":
        flush = replace(flush, volume=0)
    if fault == "ordinary_participation":
        reclaim = replace(reclaim, volume=1000)
    if fault == "reclaim_no_longer_latest":
        now += timedelta(minutes=2)
        quote = replace(quote, asof_utc=now, market_timestamp_utc=now - timedelta(seconds=1))
    if fault == "last_trade_precedes_reclaim_close":
        quote = replace(quote, market_timestamp_utc=reclaim.timestamp + timedelta(seconds=59))
    entry = replace(entry, history=replace(entry.history, bars=(first, flush, reclaim)))
    assert not _dispatch(StrategyRunner(), entry, quote, now)


@pytest.fixture
def measured_reclaim_hold(measured_reclaim):
    entry, quote, now = measured_reclaim
    reclaim = entry.history.bars[-1]
    hold = Candle(10.39, 10.46, 10.32, 10.44, 1400, reclaim.timestamp + timedelta(minutes=1))
    confirmed_at = now + timedelta(minutes=1)
    history = replace(entry.history, bars=(*entry.history.bars, hold),
                      request_dispatched_at_utc=(confirmed_at - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=confirmed_at.isoformat())
    confirmed_quote = replace(quote, bid=10.47, ask=10.49, last=10.48, asof_utc=confirmed_at,
                              market_timestamp_utc=confirmed_at - timedelta(seconds=1))
    candidate = VwapReclaimHoldReplayCandidate(entry.candidate, history, entry.target_r, entry.maximum_hold)
    return candidate, confirmed_quote, confirmed_at


def test_vwap_reclaim_hold_runner_freezes_the_original_anchor(measured_reclaim, measured_reclaim_hold):
    entry, quote, now = measured_reclaim_hold
    ordinary, ordinary_quote, first_at = measured_reclaim
    waiting = replace(entry, history=ordinary.history)
    runner = StrategyRunner()
    assert _dispatch(runner, waiting, ordinary_quote, first_at) == []
    intent, = _dispatch(runner, entry, quote, now)
    assert intent.synthetic and intent.setup_family_id == "SF_VWAP_RECLAIM"
    assert intent.trigger_id == "XL_VWAP_RECLAIM" and intent.pattern_name == "VWAP Reclaim Hold"
    assert intent.setup_metadata["vwap"] == pytest.approx(10.311667)
    assert intent.setup_metadata["hold_high"] == 10.46 and intent.stop_loss_price == 10.20
    assert intent.setup_metadata["trigger_completed_at_utc"] == (now - timedelta(seconds=2)).isoformat()
    assert intent.take_profit_price == pytest.approx(11.07)
    assert _dispatch(runner, entry, quote, now) == []

    exit_bar = Candle(10.43, 10.45, 10.26, 10.29, 1000, now + timedelta(minutes=1))
    entry_cycle = SimMarketCycle(now, "RTH", "RTH_OPEN", (entry,), {entry.symbol: quote}, {intent.decision_id: 2})
    exit_cycle = SimMarketCycle(
        exit_bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
        exit_bars={intent.decision_id: SimReplayExitBar(entry.candidate.con_id, exit_bar)},
    )
    trade, = ReplayEngine().replay_market_cycles(
        strategy_key="vwap_reclaim", cycles=[entry_cycle, exit_cycle], requested_quantity=4,
    )
    assert trade.state == PositionState.CLOSED and trade.remaining == 0
    assert trade.initial_protection == trade.entry_filled == 2
    assert trade.exit_reason == "REPLAY_VWAP_LOSS"


@pytest.mark.parametrize("fault", ["undercut", "bid_at_high", "quote_before_hold", "empty_hold", "no_reclaim"])
def test_vwap_reclaim_hold_rejects_near_misses_before_consuming_the_setup(measured_reclaim_hold, fault):
    entry, quote, now = measured_reclaim_hold
    opening, sweep, reclaim, hold = entry.history.bars
    invalid_quote = quote
    if fault == "undercut":
        hold = replace(hold, low=10.30)
    elif fault == "bid_at_high":
        invalid_quote = replace(quote, bid=hold.high)
    elif fault == "quote_before_hold":
        invalid_quote = replace(quote, market_timestamp_utc=hold.timestamp + timedelta(seconds=59))
    elif fault == "empty_hold":
        hold = replace(hold, volume=0)
    else:
        reclaim = replace(reclaim, close=10.31)
    malformed = replace(entry, history=replace(entry.history, bars=(opening, sweep, reclaim, hold)))
    runner = StrategyRunner()
    assert _dispatch(runner, malformed, invalid_quote, now) == []
    assert len(_dispatch(runner, entry, quote, now)) == 1


def test_vwap_reclaim_hold_does_not_duplicate_same_session_entry(measured_reclaim, measured_reclaim_hold):
    ordinary, quote, now = measured_reclaim
    hold, hold_quote, hold_at = measured_reclaim_hold
    runner = StrategyRunner()
    assert len(_dispatch(runner, ordinary, quote, now)) == 1
    assert _dispatch(runner, hold, hold_quote, hold_at) == []


@pytest.fixture
def measured_reclaim_retest(measured_reclaim_hold):
    hold, quote, observed = measured_reclaim_hold
    before_hold, confirmation = hold.history.bars[:-1], hold.history.bars[-1]
    retest = Candle(10.38, 10.41, 10.29, 10.37, 1200, confirmation.timestamp)
    confirmation = replace(confirmation, timestamp=confirmation.timestamp + timedelta(minutes=1))
    now = observed + timedelta(minutes=1)
    history = replace(hold.history, bars=(*before_hold, retest, confirmation),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    candidate = VwapReclaimRetestReplayCandidate(hold.candidate, history, hold.target_r, hold.maximum_hold)
    quote = replace(quote, asof_utc=now, market_timestamp_utc=now - timedelta(seconds=1))
    return candidate, quote, now


def test_vwap_reclaim_retest_uses_confirmed_retest_low_for_sim_protection(
    measured_reclaim, measured_reclaim_hold, measured_reclaim_retest,
):
    entry, quote, now = measured_reclaim_retest
    ordinary, first_quote, first_at = measured_reclaim
    hold, hold_quote, hold_at = measured_reclaim_hold
    runner = StrategyRunner()
    assert _dispatch(runner, replace(entry, history=ordinary.history), first_quote, first_at) == []
    assert _dispatch(runner, replace(entry, history=hold.history), hold_quote, hold_at) == []
    intent, = _dispatch(runner, entry, quote, now)
    assert intent.synthetic and (intent.setup_family_id, intent.trigger_id) == ("SF_VWAP_RECLAIM", "XL_VWAP_RECLAIM")
    assert intent.pattern_name == "VWAP Reclaim Retest"
    assert intent.stop_loss_price == intent.invalidation_level == 10.29
    assert intent.take_profit_price == pytest.approx(10.89)
    assert intent.setup_metadata["vwap"] == pytest.approx(10.311667)
    assert intent.setup_metadata["retest_completed_at_utc"] == entry.history.bars[-1].timestamp.isoformat()
    assert _dispatch(runner, entry, quote, now) == []

    cycle = SimMarketCycle(now, "RTH", "RTH_OPEN", (entry,), {entry.symbol: quote}, {intent.decision_id: 2})
    exit_bar = Candle(10.36, 10.41, 10.28, 10.34, 1000, now + timedelta(minutes=1))
    exit_cycle = SimMarketCycle(
        exit_bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
        exit_bars={intent.decision_id: SimReplayExitBar(entry.candidate.con_id, exit_bar)},
    )
    trade, = ReplayEngine().replay_market_cycles(
        strategy_key="vwap_reclaim", cycles=[cycle, exit_cycle], requested_quantity=4,
    )
    assert trade.state == PositionState.CLOSED and trade.remaining == trade.working_protection == 0
    assert trade.initial_protection == trade.entry_filled == 2
    assert trade.exit_reason == "REPLAY_RETEST_LOW_STOP"


@pytest.mark.parametrize("fault", ["missed_vwap", "retest_closed_below", "old_stop_lost", "not_higher",
                                   "wick_only", "quote_before_confirmation", "bid_at_confirmation_high"])
def test_vwap_reclaim_retest_refuses_weak_setup_and_keeps_valid_follow_up(measured_reclaim_retest, fault):
    entry, quote, now = measured_reclaim_retest
    previous = entry.history.bars[:-2]
    retest, confirmation = entry.history.bars[-2:]
    invalid_quote = quote
    if fault == "missed_vwap":
        retest = replace(retest, low=10.32)
    elif fault == "retest_closed_below":
        retest = replace(retest, close=10.31)
    elif fault == "old_stop_lost":
        retest = replace(retest, low=10.20)
    elif fault == "not_higher":
        confirmation = replace(confirmation, low=retest.low)
    elif fault == "wick_only":
        confirmation = replace(confirmation, close=retest.high)
    elif fault == "quote_before_confirmation":
        invalid_quote = replace(quote, market_timestamp_utc=confirmation.timestamp + timedelta(seconds=59))
    else:
        invalid_quote = replace(quote, bid=confirmation.high)
    invalid = replace(entry, history=replace(entry.history, bars=(*previous, retest, confirmation)))
    runner = StrategyRunner()
    assert _dispatch(runner, invalid, invalid_quote, now) == []
    assert len(_dispatch(runner, entry, quote, now)) == 1


@pytest.mark.parametrize("fixture_name", [
    "measured_reclaim", "measured_reclaim_hold", "measured_reclaim_retest",
])
def test_exit_refuses_fill_before_replay_entry_was_assessed(request, fixture_name):
    replay, quote, assessed = request.getfixturevalue(fixture_name)
    runner = StrategyRunner()
    intent, = _dispatch(runner, replay, quote, assessed)
    strategy = runner.strategies[0]
    bar = Candle(10.40, 10.45, 10.15, 10.25, 1000, assessed + timedelta(minutes=1))
    kwargs = dict(bar=bar, assessed_at=bar.timestamp + timedelta(minutes=1))

    # The trigger has completed, but its history receipt is still missing.
    early = assessed - timedelta(microseconds=1)
    assert datetime.fromisoformat(intent.setup_metadata["trigger_completed_at_utc"]) < early
    assert replay.history.completed_at_utc == assessed.isoformat()
    assert strategy.replay_exit_reason(intent, filled_at=early, **kwargs) is None
    expected = "REPLAY_RETEST_LOW_STOP" if fixture_name.endswith("retest") else "REPLAY_SWEEP_LOW_STOP"
    assert strategy.replay_exit_reason(intent, filled_at=assessed, **kwargs) == expected


@pytest.mark.parametrize("clock", [None, "bad", "2026-11-13T14:33:01", "2026-11-13T14:32:59+00:00"])
def test_exit_requires_valid_entry_assessment_after_trigger(measured_reclaim, clock):
    replay, quote, assessed = measured_reclaim
    runner = StrategyRunner()
    intent, = _dispatch(runner, replay, quote, assessed)
    intent.setup_metadata["entry_assessed_at_utc"] = clock
    bar = Candle(10.40, 10.45, 10.15, 10.25, 1000, assessed + timedelta(minutes=1))
    assert runner.strategies[0].replay_exit_reason(
        intent, bar=bar, filled_at=assessed, assessed_at=bar.timestamp + timedelta(minutes=1),
    ) is None


@pytest.mark.parametrize("variant", ["original_first", "revised_first", "matching"])
def test_p06_same_cycle_variants_require_an_agreed_proposal(measured_reclaim, variant):
    original, quote, now = measured_reclaim
    first, prior, trigger = original.history.bars
    revised = replace(original, history=replace(
        original.history, bars=(first, replace(prior, low=10.19), trigger),
    ))
    peer_row = replace(original.candidate, symbol="PEER", con_id=84)
    peer_identity = replace(original.history.contract_identity, symbol=peer_row.symbol, con_id=peer_row.con_id)
    peer = replace(original, candidate=peer_row, history=replace(
        original.history, contract_identity=peer_identity, dispatched_contract_identity=peer_identity,
    ))
    snapshots = {original.symbol: quote, peer.symbol: replace(quote, symbol=peer.symbol, con_id=peer_row.con_id)}
    runner = StrategyRunner()

    def dispatch(rows):
        return runner.process(
            strategy_key="vwap_reclaim", watchlist=rows, snapshots=snapshots, session_label="RTH",
            timestamp_utc=now.isoformat(), mode=RunMode.SIM, session_phase="RTH_OPEN",
        )

    if variant == "matching":
        entries = [original, replace(original), peer]
        expected = [original.symbol, peer.symbol]
    elif variant == "original_first":
        entries = [original, peer, revised]
        expected = [peer.symbol]
    else:
        entries = [revised, peer, original]
        expected = [peer.symbol]

    intents = dispatch(entries)
    assert [intent.symbol for intent in intents] == expected
    assert all(intent.synthetic and intent.stop_loss_price == 10.20 for intent in intents)
    assert dispatch([peer]) == []
    if variant == "matching":
        assert dispatch([original]) == []
    else:
        retry, = dispatch([original])
        assert retry.symbol == original.symbol and retry.stop_loss_price == 10.20
