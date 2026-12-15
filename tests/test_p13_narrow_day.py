from dataclasses import replace
from datetime import timedelta
import json

import pytest

from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.volatility_contraction_breakout.strategy import NarrowDayReplayCandidate
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_relative_strength_rotation_replay import rotation
from test_volatility_contraction_replay import _dispatch


@pytest.fixture
def narrow(rotation, monkeypatch):
    item, _, quotes, now = rotation
    configure_measured_replay(monkeypatch, "volatility_contraction_breakout",
                              MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-10-01", "2026-11-03")),
                              MARKET_HOLIDAYS=set(), MARKET_HALF_DAYS=set())
    days = [Candle(10.2, 11., 9.5, 10.1, 200000, day.timestamp) for day in item.daily_history[-7:]]
    days[-1] = replace(days[-1], high=10.60, low=9.95)
    replay = NarrowDayReplayCandidate(item.candidate, item.history, item.target_r, item.maximum_hold,
                                     replace(item.daily_history, bars=tuple(days)), "NR4")
    return replay, quotes[item.symbol], now


@pytest.mark.parametrize("variant", ["NR4", "NR7", "INSIDE_DAY", "ID_NR4", "ID_NR7"])
def test_narrow_day_entry_and_exit(narrow, variant):
    replay, quote, now = narrow
    replay = replace(replay, variant=variant)
    runner = StrategyRunner()
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.setup_metadata["narrow_day_variant"] == variant and intent.stop_loss_price == 9.95
    assert _dispatch(runner, replay, quote, now) == []
    from src.strategies.volatility_contraction_breakout.strategy import VolatilityContractionBreakoutStrategy
    bar = Candle(10.67, 10.68, 10.53, 10.56, 1600, now + timedelta(minutes=1))
    assert VolatilityContractionBreakoutStrategy().replay_exit_reason(
        intent, bar=bar, assessed_at=bar.timestamp + timedelta(minutes=1), filled_at=now,
    ) == "REPLAY_NARROW_DAY_FAILED"


def test_conflicting_narrow_day_stops_leave_contract_available_for_later_scan(narrow):
    replay, quote, now = narrow
    daily = replay.daily_history
    revised_bars = (*daily.bars[:-1], replace(daily.bars[-1], low=9.94))
    revised = replace(replay, daily_history=replace(daily, bars=revised_bars))
    runner = StrategyRunner()
    assert runner.process(
        strategy_key="volatility_contraction_breakout", watchlist=[replay, revised],
        snapshots={replay.symbol: quote}, session_label="RTH",
        timestamp_utc=now.isoformat(), mode=RunMode.SIM, session_phase="RTH_OPEN",
    ) == []
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.stop_loss_price == 9.95


@pytest.mark.parametrize("fault", ["wrong_interval", "missing_session", "future_receipt", "tie",
                                   "not_inside", "nr7_only", "contract", "late_entry", "paper"])
def test_narrow_day_rejections(narrow, fault):
    replay, quote, now = narrow
    daily = replay.daily_history
    days = list(daily)
    if fault == "wrong_interval":
        daily = replace(daily, request_spec=replace(daily.request_spec, bar_size_setting="1 week"))
    elif fault == "missing_session":
        del days[-2]
    elif fault == "future_receipt":
        daily = replace(daily, completed_at_utc=now.isoformat())
    elif fault == "contract":
        identity = replace(daily.contract_identity, primary_exchange="OTHER")
        daily = replace(daily, contract_identity=identity, dispatched_contract_identity=identity)
    elif fault == "tie":
        days[-3] = replace(days[-1], timestamp=days[-3].timestamp)
    elif fault == "not_inside":
        days[-2] = replace(days[-2], high=10.60)
        replay = replace(replay, variant="ID_NR4")
    elif fault == "nr7_only":
        days[0] = replace(days[0], low=10.0, high=10.4)
        assert _dispatch(StrategyRunner(), replace(replay, daily_history=replace(daily, bars=tuple(days))), quote, now)
        replay = replace(replay, variant="NR7")
    elif fault == "late_entry":
        bars = list(replay.history)
        bars[-2] = replace(bars[-2], high=10.62)
        replay = replace(replay, history=replace(replay.history, bars=tuple(bars)))
    replay = replace(replay, daily_history=replace(daily, bars=tuple(days)))
    mode = RunMode.PAPER if fault == "paper" else RunMode.SIM
    assert _dispatch(StrategyRunner(), replay, quote, now, mode=mode) == []

def test_standalone_inside_day_can_qualify_when_neither_narrow_range_family_does(narrow):
    replay, quote, now = narrow
    days = list(replay.daily_history)
    days[-3] = replace(days[-3], low=10.05, high=10.25)
    replay = replace(replay, daily_history=replace(replay.daily_history, bars=tuple(days)))
    for variant in ["ID_NR4", "ID_NR7"]:
        assert not _dispatch(StrategyRunner(), replace(replay, variant=variant), quote, now)
    assert _dispatch(StrategyRunner(), replace(replay, variant="INSIDE_DAY"), quote, now)


@pytest.mark.parametrize("fault", [None, "depth", "volume", "rising_lows", "ambiguous_turn", "short_history", "far_from_pivot"])
def test_daily_progressive_vcp_requires_three_confirmed_shrinking_swings(narrow, rotation, fault):
    from src.strategies.volatility_contraction_breakout.strategy import DailyVcpReplayCandidate
    template, quote, now = narrow
    source = rotation[0].daily_history
    closes = [8.8, 8.9, 9.1, 9.5, 10.0, 10.56, 10.0, 9.30, 9.6, 10.1,
              10.57, 10.2, 9.7, 9.9, 10.3, 10.58, 10.3, 9.94, 10.12, 10.32]
    days = [Candle(c, c+.02, c-.02, c, {7: 3000, 12: 2000, 17: 1000}.get(i, 2500), old.timestamp)
            for i, (c, old) in enumerate(zip(closes, source[-20:]))]
    if fault == "depth":
        days[15] = replace(days[15], high=10.97)
    elif fault == "volume":
        days[17] = replace(days[17], volume=2000)
    elif fault == "rising_lows":
        days[17] = replace(days[17], low=9.60)
    elif fault == "ambiguous_turn":
        days[7] = replace(days[7], high=10.61)
    elif fault == "short_history":
        del days[0]
    elif fault == "far_from_pivot":
        days[-1] = replace(days[-1], close=9.99, low=9.98)
    daily = replace(source, bars=tuple(days))
    candidate = DailyVcpReplayCandidate(template.candidate, template.history, template.target_r,
                                        template.maximum_hold, daily)
    intents = _dispatch(StrategyRunner(), candidate, quote, now)
    if fault:
        assert not intents
        return
    intent, = intents
    assert intent.setup_metadata["daily_vcp_variant"] == "DAILY_VCP"
    assert intent.setup_metadata["daily_trough_volumes"] == [3000, 2000, 1000]
    assert intent.stop_loss_price == pytest.approx(9.92)
    assert intent.setup_metadata["daily_high"] == pytest.approx(10.60)
