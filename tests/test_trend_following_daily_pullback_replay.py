from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.trend_following_classic.strategy import DailyPullbackReplayCandidate, WeeklyBreakoutReplayCandidate
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_relative_strength_rotation_replay import rotation
from test_sim_market_replay import forbid_broker


STRATEGY_KEY = "trend_following_classic"


@pytest.fixture
def daily_pullback(rotation, monkeypatch):
    template, _, quotes, assessed = rotation
    configure_measured_replay(
        monkeypatch, STRATEGY_KEY,
        MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-10-28", "2026-11-04")),
        MARKET_HOLIDAYS=set(), MARKET_HALF_DAYS=set(),
    )
    one_day = timedelta(days=1)
    now = assessed + one_day
    minute_bars = tuple(replace(bar, timestamp=bar.timestamp + one_day) for bar in template.history)
    intraday = replace(template.history, bars=minute_bars, completed_at_utc=now.isoformat(),
                       request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat())
    base = Candle(9.42, 9.60, 9.35, 9.55, 100000, datetime(2026, 10, 29, 20, tzinfo=timezone.utc))
    advance = Candle(9.59, 10.10, 9.57, 10.05, 140000, datetime(2026, 10, 30, 20, tzinfo=timezone.utc))
    retreat = Candle(10.06, 10.08, 9.70, 9.80, 80000, datetime(2026, 11, 2, 21, tzinfo=timezone.utc))
    opened = minute_bars[0].timestamp
    daily = replace(
        template.daily_history, bars=(base, advance, retreat),
        request_dispatched_at_utc=(opened - timedelta(seconds=2)).isoformat(),
        completed_at_utc=opened.isoformat(),
    )
    candidate = DailyPullbackReplayCandidate(
        template.candidate, intraday, template.target_r, template.maximum_hold, daily,
    )
    quote = replace(quotes[template.symbol], asof_utc=now, market_timestamp_utc=now - timedelta(seconds=1))
    return candidate, quote, now


def _process(runner, replay, quote, now, mode=RunMode.SIM):
    return runner.process(
        strategy_key=STRATEGY_KEY, watchlist=[replay, {"symbol": "AAPL"}], snapshots={replay.symbol: quote},
        session_label="RTH", session_phase="RTH_OPEN", mode=mode, timestamp_utc=now.isoformat(),
    )


def test_p18_daily_pullback_uses_causal_ema_reclaim_and_the_owned_sim_lifecycle(daily_pullback):
    replay, quote, now = daily_pullback
    runner = StrategyRunner()
    intent, = _process(runner, replay, quote, now)
    assert intent.synthetic and (intent.setup_family_id, intent.trigger_id) == ("SF_DAILY_TREND_PULLBACK", "XL_EMA_RECLAIM")
    assert intent.setup_metadata["daily_setup_close_utc"] == "2026-11-02T21:00:00+00:00"
    assert intent.setup_metadata["route_trigger"] == "XL_EMA_PULLBACK_BREAKOUT"
    assert intent.stop_loss_price == 10.40
    assert _process(runner, replay, quote, now) == []

    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {quote.symbol: quote}, {intent.decision_id: 2})
    bar = Candle(10.61, 10.64, 10.47, 10.52, 1100, now + timedelta(minutes=1))
    from src.strategies.trend_following_classic.strategy import TrendFollowingClassicStrategy
    exit_reason = TrendFollowingClassicStrategy().replay_exit_reason
    observed = bar.timestamp + timedelta(minutes=1)
    assert exit_reason(intent, bar=bar, assessed_at=observed, filled_at=now) is not None
    assert exit_reason(intent, bar=bar, assessed_at=observed, filled_at=now - timedelta(microseconds=1)) is None

    exit_cycle = SimMarketCycle(
        bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
        exit_bars={intent.decision_id: SimReplayExitBar(replay.candidate.con_id, bar)},
    )
    held, = ReplayEngine().replay_market_cycles(strategy_key=STRATEGY_KEY, cycles=[entry], requested_quantity=4)
    assert held.state == PositionState.PARTIALLY_FILLED
    assert held.initial_protection == held.working_protection == 2
    settled, = ReplayEngine().replay_market_cycles(strategy_key=STRATEGY_KEY, cycles=[entry, exit_cycle], requested_quantity=4)
    assert settled.state == PositionState.CLOSED and settled.remaining == settled.working_protection == 0
    assert settled.exit_reason == "REPLAY_DAILY_PULLBACK_FAILURE"


@pytest.mark.parametrize("fault", ["wrong_contract", "reused_request", "gap", "late_daily", "lost_support", "minute_not_closed"])
def test_p18_daily_pullback_rejects_bad_context_and_unconfirmed_trigger(daily_pullback, fault):
    replay, quote, now = daily_pullback
    daily = replay.daily_history
    base, advance, pullback = daily
    if fault == "wrong_contract":
        identity = replace(daily.contract_identity, primary_exchange="OTHER")
        daily = replace(daily, contract_identity=identity, dispatched_contract_identity=identity)
    elif fault == "reused_request":
        daily = replace(daily, request_id=replay.history.request_id)
    elif fault == "gap":
        daily = replace(daily, bars=(replace(base, timestamp=base.timestamp - timedelta(days=1)), advance, pullback))
    elif fault == "late_daily":
        daily = replace(daily, completed_at_utc=now.isoformat())
    elif fault == "lost_support":
        daily = replace(daily, bars=(base, advance, replace(pullback, low=9.50, close=9.59)))
    else:
        quote = replace(quote, market_timestamp_utc=now - timedelta(seconds=3))
    assert _process(StrategyRunner(), replace(replay, daily_history=daily), quote, now) == []


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY])
def test_p18_daily_pullback_has_only_sim_authority(daily_pullback, mode):
    replay, quote, now = daily_pullback
    assert _process(StrategyRunner(), replay, quote, now, mode) == []


@pytest.mark.parametrize("conflicting_weekly", [False, True])
def test_p18_gives_weekly_proposals_priority_over_daily_pullback(daily_pullback, conflicting_weekly):
    replay, quote, now = daily_pullback
    monday = now - timedelta(days=1)
    minute_bars = tuple(replace(bar, timestamp=bar.timestamp - timedelta(days=1)) for bar in replay.history)
    opened = minute_bars[0].timestamp
    intraday = replace(replay.history, bars=minute_bars, completed_at_utc=monday.isoformat(),
                       request_dispatched_at_utc=(monday - timedelta(seconds=1)).isoformat())
    daily_times = tuple(datetime(2026, 10, day, 20, tzinfo=timezone.utc) for day in (28, 29, 30))
    daily = replace(
        replay.daily_history, bars=tuple(replace(bar, timestamp=when) for bar, when in zip(replay.daily_history, daily_times)),
        request_dispatched_at_utc=(opened - timedelta(seconds=2)).isoformat(), completed_at_utc=opened.isoformat(),
    )
    daily_candidate = replace(replay, history=intraday, daily_history=daily)
    weekly = replace(
        daily, request_id=daily.request_id + 1,
        bars=(Candle(9.80, 10.60, 9.70, 10.20, 200_000, datetime(2026, 10, 26, 4, tzinfo=timezone.utc)),),
        request_spec=replace(daily.request_spec, bar_size_setting="1 week", timestamp_semantics="SIM_WEEK_START"),
    )
    weekly_candidate = WeeklyBreakoutReplayCandidate(
        replay.candidate, intraday, replay.target_r, replay.maximum_hold, weekly,
    )
    quote = replace(quote, asof_utc=monday, market_timestamp_utc=monday - timedelta(seconds=1))
    daily_intent, = _process(StrategyRunner(), daily_candidate, quote, monday)
    assert daily_intent.setup_family_id == "SF_DAILY_TREND_PULLBACK"

    watchlist = [daily_candidate, weekly_candidate]
    if conflicting_weekly:
        watchlist.append(replace(weekly_candidate, target_r=weekly_candidate.target_r + 1))
    intents = StrategyRunner().process(
        strategy_key=STRATEGY_KEY, watchlist=watchlist, snapshots={quote.symbol: quote},
        session_label="RTH", session_phase="RTH_OPEN", mode=RunMode.SIM, timestamp_utc=monday.isoformat(),
    )
    if conflicting_weekly:
        assert intents == []
    else:
        assert [intent.setup_family_id for intent in intents] == ["SF_WEEKLY_BASE_BREAKOUT"]
