from dataclasses import replace
from datetime import timedelta
import json

import pytest

from src.core.position_lifecycle_engine import PositionState
from src.core.sim_market_replay import SimReplayExitBar
from src.risk.risk_engine import RISK_PROFILES
from src.strategies.common.candles.candle_types import Candle
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_sim_market_replay import _opening_order, _other_opening, _run, forbid_broker


@pytest.mark.parametrize("limit", ["daily_max_loss_pct", "daily_max_trades"])
def test_measured_sim_profile_counts_owned_closes_before_later_decisions(measured_opening, monkeypatch, limit):
    candidate, _, now = measured_opening
    original, first = _opening_order(measured_opening, fill=4)
    other, second = _other_opening(measured_opening, delay=2)
    configure_measured_replay(monkeypatch, "opening_drive", RISK_ACCOUNT_EQUITY=1000.0)
    original_policy = RISK_PROFILES["NORMAL"]
    bar = Candle(10.39, 10.45, 10.25, 10.28, 1300, now + timedelta(minutes=1))
    second_with_exit = replace(second, exit_bars={original: SimReplayExitBar(candidate.candidate.con_id, bar)})
    allowed = _run([first, second_with_exit])
    assert [trade.decision_id for trade in allowed] == [original, other]
    assert allowed[0].state == PositionState.CLOSED

    threshold = 0.04 if limit == "daily_max_loss_pct" else 1
    monkeypatch.setitem(RISK_PROFILES, "NORMAL", replace(original_policy, **{limit: threshold}))
    actual = _run([first, second_with_exit])
    assert [trade.decision_id for trade in actual] == [original]
    assert actual[0].state == PositionState.CLOSED and actual[0].remaining == 0


def test_measured_sim_daily_profile_follows_replay_date_not_host_date(measured_opening, monkeypatch):
    candidate, _, now = measured_opening
    original, first = _opening_order(measured_opening, fill=4)
    other, next_session = _other_opening(measured_opening, days=3)
    configure_measured_replay(monkeypatch, "opening_drive", RISK_ACCOUNT_EQUITY=1000.0,
                              MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-11-12", "2026-11-16")))
    monkeypatch.setitem(RISK_PROFILES, "NORMAL",
                        replace(RISK_PROFILES["NORMAL"], daily_max_loss_pct=0.04, daily_max_trades=1))
    bar = Candle(10.39, 10.45, 10.25, 10.28, 1300, now + timedelta(minutes=1))
    close = replace(first, assessed_at=bar.timestamp + timedelta(minutes=1), candidates=(), snapshots={},
                    entry_fills={}, exit_bars={original: SimReplayExitBar(candidate.candidate.con_id, bar)})
    assert [trade.decision_id for trade in _run([first, close, next_session])] == [original, other]
