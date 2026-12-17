from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayEntryFill, SimReplayExitBar
from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.trend_following_classic.strategy import WeeklyBreakoutReplayCandidate
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_sim_market_replay import forbid_broker


STRATEGY_KEY = "trend_following_classic"


@pytest.fixture
def weekly_breakout(measured_opening, monkeypatch):
    opening, quote, assessed = measured_opening
    configure_measured_replay(
        monkeypatch, STRATEGY_KEY,
        MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-11-13", "2026-11-17")),
    )
    offset = timedelta(days=3)
    bars = tuple(replace(bar, timestamp=bar.timestamp + offset) for bar in opening.history)
    now = assessed + offset
    quote = replace(quote, asof_utc=now, market_timestamp_utc=now - timedelta(seconds=1))
    intraday = replace(opening.history, bars=bars, completed_at_utc=now.isoformat(),
                       request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat())
    week_start = datetime(2026, 11, 9, 5, tzinfo=timezone.utc)
    weekly = replace(
        intraday, request_id=118,
        bars=(Candle(9.80, 10.30, 9.70, 10.20, 200_000, week_start),),
        request_spec=replace(intraday.request_spec, bar_size_setting="1 week", what_to_show="ADJUSTED_LAST",
                             format_date=1, timestamp_semantics="SIM_WEEK_START"),
        completed_at_utc=bars[0].timestamp.isoformat(),
        request_dispatched_at_utc=(bars[0].timestamp - timedelta(seconds=2)).isoformat(),
    )
    replay = WeeklyBreakoutReplayCandidate(opening.candidate, intraday, opening.target_r,
                                           opening.maximum_hold, weekly)
    return replay, quote, now


def _process(runner, replay, quote, now, *, mode=RunMode.SIM, watchlist=None):
    return runner.process(
        strategy_key=STRATEGY_KEY, watchlist=[replay] if watchlist is None else watchlist,
        snapshots={replay.symbol: quote}, mode=mode, session_label="RTH", session_phase="RTH_OPEN",
        timestamp_utc=now.isoformat(),
    )


@pytest.mark.parametrize("variant", ["revised_first", "revised_last", "agreeing"])
def test_p18_weekly_proposals_resolve_before_reserving_contracts(weekly_breakout, variant):
    replay, quote, now = weekly_breakout
    bars = replay.history.bars
    revised_bars = (*bars[:-2], replace(bars[-2], low=10.09), bars[-1])
    revised = replace(replay, history=replace(replay.history, bars=revised_bars))
    variants = {
        "revised_first": [revised, replay],
        "revised_last": [replay, revised],
        "agreeing": [replay, replay],
    }[variant]

    identity = replace(replay.history.contract_identity, symbol="PEER", con_id=replay.candidate.con_id + 1)
    peer = replace(
        replay,
        candidate=replace(replay.candidate, symbol=identity.symbol, con_id=identity.con_id),
        history=replace(replay.history, contract_identity=identity, dispatched_contract_identity=identity),
        weekly_history=replace(
            replay.weekly_history, contract_identity=identity, dispatched_contract_identity=identity,
        ),
    )
    runner = StrategyRunner()
    intents = runner.process(
        strategy_key=STRATEGY_KEY, watchlist=[*variants, peer],
        snapshots={replay.symbol: quote, peer.symbol: replace(quote, symbol=peer.symbol, con_id=identity.con_id)},
        mode=RunMode.SIM, session_label="RTH", session_phase="RTH_OPEN", timestamp_utc=now.isoformat(),
    )
    if variant == "agreeing":
        assert [intent.symbol for intent in intents] == [replay.symbol, peer.symbol]
    else:
        assert [intent.symbol for intent in intents] == [peer.symbol]
        intent, = _process(runner, replay, quote, now)
        assert intent.stop_loss_price == 10.10
    assert _process(runner, replay, quote, now) == []


@pytest.mark.parametrize("fault", ["foreign_contract", "partial", "unadjusted", "late_completion", "current_week",
                                   "wick_only", "already_above", "previous_break_then_reclaim", "weak_volume", "quote_below"])
def test_p18_rejects_bad_weekly_context_or_minute_confirmation(weekly_breakout, fault):
    replay, quote, now = weekly_breakout
    weekly = replay.weekly_history
    bars = replay.history.bars
    if fault == "foreign_contract":
        weekly = replace(weekly, dispatched_contract_identity=replace(weekly.contract_identity, con_id=55))
    elif fault == "partial":
        weekly = replace(weekly, partial_count=1)
    elif fault == "unadjusted":
        weekly = replace(weekly, request_spec=replace(weekly.request_spec, what_to_show="TRADES"))
    elif fault == "late_completion":
        weekly = replace(weekly, completed_at_utc=now.isoformat())
    elif fault == "current_week":
        weekly = replace(weekly, bars=(replace(weekly[0], timestamp=weekly[0].timestamp + timedelta(days=7)),))
    elif fault == "wick_only":
        bars = (*bars[:-1], replace(bars[-1], close=weekly[0].high))
    elif fault == "already_above":
        bars = (*bars[:-2], replace(bars[-2], close=10.31, high=10.32), bars[-1])
    elif fault == "previous_break_then_reclaim":
        bars = (*bars[:-3], replace(bars[-3], close=10.31, high=10.32), *bars[-2:])
    elif fault == "weak_volume":
        bars = (*bars[:-1], replace(bars[-1], volume=bars[-2].volume))
    else:
        quote = replace(quote, bid=10.29, ask=10.31, last=10.30)
    bad = replace(replay, weekly_history=weekly, history=replace(replay.history, bars=bars))
    assert _process(StrategyRunner(), bad, quote, now, watchlist=[bad, {"symbol": "AAPL"}]) == []


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY])
def test_p18_measured_weekly_breakout_keeps_existing_sim_boundary(weekly_breakout, mode):
    replay, quote, now = weekly_breakout
    assert _process(StrategyRunner(), replay, quote, now, mode=mode) == []


def test_p18_measured_breakout_uses_shared_owned_lifecycle(weekly_breakout):
    replay, quote, now = weekly_breakout
    runner = StrategyRunner()
    intent, = _process(runner, replay, quote, now)
    assert intent.synthetic and (intent.setup_family_id, intent.trigger_id) == ("SF_WEEKLY_BASE_BREAKOUT", "XL_RANGE_BREAK")
    assert intent.setup_metadata["prior_week_high"] == 10.30
    assert intent.stop_loss_price == intent.invalidation_level == 10.10
    assert _process(runner, replay, quote, now) == []

    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {quote.symbol: quote})
    fill = SimMarketCycle(now + timedelta(minutes=1), "RTH", "RTH_OPEN", later_entry_fills={
        intent.decision_id: SimReplayEntryFill(replay.candidate.con_id, 2, quote.ask),
    })
    bar = Candle(10.43, 10.46, 10.25, 10.28, 1000, now + timedelta(minutes=2))
    from src.strategies.trend_following_classic.strategy import TrendFollowingClassicStrategy
    exit_reason = TrendFollowingClassicStrategy().replay_exit_reason
    observed = bar.timestamp + timedelta(minutes=1)
    assert exit_reason(intent, bar=bar, assessed_at=observed, filled_at=now) is not None
    assert exit_reason(intent, bar=bar, assessed_at=observed, filled_at=now - timedelta(microseconds=1)) is None

    close = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN", exit_bars={
        intent.decision_id: SimReplayExitBar(replay.candidate.con_id, bar),
    })

    def run(*cycles):
        trade, = ReplayEngine().replay_market_cycles(strategy_key=STRATEGY_KEY, cycles=cycles, requested_quantity=4)
        return trade

    assert run(entry).state == PositionState.PENDING_ENTRY
    managed = run(entry, fill)
    assert managed.state == PositionState.PARTIALLY_FILLED
    assert managed.entry_filled == managed.working_protection == 2
    closed = run(entry, fill, close)
    assert closed.state == PositionState.CLOSED and closed.remaining == closed.working_protection == 0
    assert closed.exit_reason == "REPLAY_WEEKLY_BREAKOUT_FAILURE"


def test_p18_replay_refuses_switch_to_allocator_after_its_entry(weekly_breakout, monkeypatch):
    replay, quote, now = weekly_breakout
    intent, = _process(StrategyRunner(), replay, quote, now)
    entry = SimMarketCycle(
        now, "RTH", "RTH_OPEN", (replay,), {quote.symbol: quote}, entry_fills={intent.decision_id: 2},
    )
    bar = Candle(10.43, 10.46, 10.25, 10.28, 1000, now + timedelta(minutes=1))
    close = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN", exit_bars={
        intent.decision_id: SimReplayExitBar(replay.candidate.con_id, bar),
    })

    def reject_exit(*args, **kwargs):
        pytest.fail("Switching strategies must leave the previous owner's fill untouched")

    def switched_cycles():
        yield entry
        configure_measured_replay(monkeypatch, "regime_adaptive_meta_allocator")
        monkeypatch.setattr(PostFillLifecycleEngine, "record_exit_fill", reject_exit)
        yield close

    with pytest.raises(ValueError, match="requires the selected strategy"):
        ReplayEngine().replay_market_cycles(strategy_key=STRATEGY_KEY, cycles=switched_cycles(), requested_quantity=4)
