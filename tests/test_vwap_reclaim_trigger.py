from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import pytest

from src.config.config_resolver import set_config_overrides
from src.core.engines.trigger_engine import TriggerEngine
from src.strategies.common.candles.candle_types import Candle
from test_next_session_catalyst import receipt


@pytest.fixture
def anchored_reclaim():
    set_config_overrides({
        "MARKET_SESSION_COVERAGE": json.dumps(receipt("2026-11-12", "2026-11-13")),
        "SESSION_PHASE_OVERRIDE": "",
    })
    start = datetime(2026, 11, 13, 14, 30, tzinfo=timezone.utc)
    bars = [
        Candle(10.0, 10.2, 9.8, 10.0, 1000, start),
        Candle(9.9, 10.0, 9.4, 9.6, 1000, start + timedelta(minutes=1)),
        Candle(9.6, 10.3, 9.55, 10.15, 1500, start + timedelta(minutes=2)),
    ]
    setup = {
        "setup_family_id": "SF_VWAP_RECLAIM",
        "required_trigger_types": ["XL_VWAP_RECLAIM"],
        "source": "measured_vwap_replay",
        "trigger_level": 9.833333, "stop_level": 9.4, "invalidation_level": 9.4,
        "execution_stream": {"stream_provenance": "PRESENT",
                             "observed_at_utc": (start + timedelta(minutes=3)).isoformat(),
                             "execution_trigger_timeframe": "1m"},
    }
    try:
        yield bars, setup
    finally:
        set_config_overrides(None)


def _trigger(bars, setup):
    trigger, = TriggerEngine().evaluate_triggers(symbol="VWAP", candles=bars, setups=[setup], levels={}, structure={})
    return trigger


def test_registered_vwap_reclaim_freezes_vwap_before_the_reclaim(anchored_reclaim):
    bars, setup = anchored_reclaim
    setup = {key: value for key, value in setup.items() if key != "trigger_level"}
    trigger = _trigger(bars, setup)
    assert trigger["trigger_type"] == "XL_VWAP_RECLAIM" and trigger["trigger_ready_now"]
    assert trigger["trigger_price_reference"] == pytest.approx(9.833333)
    assert trigger["invalidation_price_reference"] == trigger["stop_price_reference"] == 9.4


@pytest.mark.parametrize("fault", ["wick_only", "touch", "zero_reclaim_volume", "no_flush", "forming",
                                  "missing_anchor", "stale_open", "unreviewed_anchor", "stop_mismatch"])
def test_registered_vwap_reclaim_refuses_unmeasured_breaks(anchored_reclaim, fault):
    bars, setup = anchored_reclaim
    if fault == "wick_only":
        bars[-1] = replace(bars[-1], close=9.7)
    if fault == "touch":
        bars[-1] = replace(bars[-1], close=9.833333)
    if fault == "zero_reclaim_volume":
        bars[-1] = replace(bars[-1], volume=0)
    if fault == "no_flush":
        bars[-2] = replace(bars[-2], close=9.95)
    if fault == "forming":
        setup["execution_stream"]["observed_at_utc"] = (bars[-1].timestamp + timedelta(seconds=59)).isoformat()
    if fault == "missing_anchor":
        bars = bars[1:]
    if fault == "stale_open":
        bars = [replace(bar, timestamp=bar.timestamp - timedelta(days=1)) for bar in bars]
    if fault == "unreviewed_anchor":
        setup["trigger_level"] = 9.7
    if fault == "stop_mismatch":
        setup["stop_level"] = 9.2
    assert not _trigger(bars, setup)["trigger_ready_now"]
