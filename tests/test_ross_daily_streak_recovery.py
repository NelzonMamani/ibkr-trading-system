"""Offline recovery of one-share Ross outcomes across the New York day boundary."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.core.daily_risk_governor import DailyRiskGovernor, DailyRiskDecisionStatus
from src.core.event_collector import EventCollector
from src.core.events import SystemEvent
from test_p10_daily_risk_governor import _reset_config, _set_config


@pytest.mark.parametrize("losses", [2, 3])
def test_recovered_streak_uses_net_and_counts_each_close_once(losses):
    _set_config(DAILY_RISK_TIMEZONE="America/New_York", DAILY_RISK_MAX_CONSECUTIVE_LOSSES=3)
    midnight = datetime(2026, 12, 16, 5, tzinfo=timezone.utc)
    now = midnight - timedelta(seconds=1)
    # A profitable close interrupts the earlier loss. Later gross winners
    # become losses after fees. Recover out of order with one duplicated event.
    rows = []
    for index, net in enumerate([-.01, .10] + [-.01] * losses):
        rows.append(dict(trade_id=f"trade-{index}", strategy_name="ross_momentum",
                         symbol="FIX", quantity=1, net_realised_pnl=net,
                         gross_realised_pnl=round(net + .04, 2), commission=.04,
                         closed_at=(now - timedelta(minutes=6-index)).isoformat()))
    storage = SimpleNamespace(run_id="offline", _store=SimpleNamespace(
        fetch_trade_outcomes=lambda run_id: list(reversed(rows))))
    events = EventCollector()
    events.record_event(SystemEvent(event_type="TRADE_CLOSED", source="fixture",
        timestamp=datetime.fromisoformat(rows[-1]["closed_at"]), payload=dict(rows[-1])))
    governor = DailyRiskGovernor(storage_engine=storage, event_collector=events)
    governor.recover(run_mode="PAPER", now=now)
    result = governor.evaluate(run_mode="PAPER", now=now)
    assert result.daily_trade_count == losses + 2
    assert result.realized_pnl == pytest.approx(.09 - .01 * losses)
    assert result.consecutive_losses == losses
    assert result.blocks_new_entries is (losses == 3)
    if losses == 3:
        assert result.reason == "MAX_CONSECUTIVE_LOSSES"
        assert result.status == DailyRiskDecisionStatus.MANAGED_ONLY
    fresh = governor.evaluate(run_mode="PAPER", now=midnight)
    assert fresh.daily_trade_count == fresh.consecutive_losses == 0
    assert not fresh.blocks_new_entries
