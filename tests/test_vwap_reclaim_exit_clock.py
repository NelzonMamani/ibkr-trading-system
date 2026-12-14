"""Validate chronology at P06's SIM replay exit boundary."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.strategies.common.candles.candle_types import Candle
from src.strategies.vwap_reclaim.strategy import VwapReclaimStrategy


@pytest.mark.parametrize("pattern", ["VWAP Reclaim", "VWAP Reclaim Hold", "VWAP Reclaim Retest"])
@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_exit_requires_completed_trigger_before_sim_fill(pattern, offset):
    strategy = VwapReclaimStrategy()
    end = datetime(2026, 12, 14, 14, 37, tzinfo=timezone.utc)
    metadata = dict(trigger_completed_at_utc=end.isoformat(), entry_assessed_at_utc=end.isoformat(),
                    vwap=10.30,
                    opening_cutoff_utc=(end + timedelta(minutes=45)).isoformat(),
                    replay_maximum_hold_seconds=300)
    intent = SimpleNamespace(strategy_name=strategy.name, trigger_id="XL_VWAP_RECLAIM",
                             synthetic=True, direction="LONG", pattern_name=pattern,
                             setup_metadata=metadata, stop_loss_price=10.20, take_profit_price=10.80)
    bar = Candle(10.40, 10.45, 10.15, 10.25, 1000, end + timedelta(minutes=1))
    result = strategy.replay_exit_reason(intent, bar=bar, assessed_at=end + timedelta(minutes=2),
                                         filled_at=end + timedelta(microseconds=offset))
    expected = "REPLAY_RETEST_LOW_STOP" if pattern.endswith("Retest") else "REPLAY_SWEEP_LOW_STOP"
    assert result == (None if offset < 0 else expected)
