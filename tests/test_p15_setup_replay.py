from dataclasses import replace
from datetime import datetime, time, timedelta, timezone
from math import exp
from zoneinfo import ZoneInfo
import json

import pytest

from src.config.runtime_config import RunMode
from src.strategies.pairs_divergence_reversion.setup_replay import (
    PairSetupRequest, assess_pair_setup, qualified_trigger,
)
from test_next_session_catalyst import receipt
from test_pair_spread_reentry_research import paired_daily_closes, _process
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening

@pytest.mark.parametrize("family,scores", [
    ("SF_PAIR_DIVERGENCE", (.5, 1.5)),
    ("SF_ZSCORE_EXTREME", (1.5, 2.5)),
    ("SF_SPREAD_REVERSION", (2.5, 1.5)),
    ("SF_MEAN_REVERSION_SEQUENCE", (3, 2.5, 1.5)),
])
def test_each_setup_measures_its_own_symmetric_trigger(family,scores):
    for sign in (-1, 1):
        assert qualified_trigger(family, tuple(sign*x for x in scores),
                                 entry_threshold=2, divergence_threshold=1)
    assert not qualified_trigger(family, (.5, .5, .5), entry_threshold=2, divergence_threshold=1)


def test_ratio_is_reached_through_runner(paired_daily_closes, monkeypatch, capsys):
    candidate, assessed = paired_daily_closes
    configure_measured_replay(monkeypatch, "pairs_divergence_reversion",
                              MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-09-01", "2026-11-16")),
                              MARKET_HOLIDAYS=set(), MARKET_HALF_DAYS=set())
    last = candidate.left.outcomes[-1].timestamp
    days = sorted((last.date()-timedelta(days=i) for i in range(50)
                   if (last.date()-timedelta(days=i)).weekday()<5))[-22:]
    closes = [datetime.combine(d, time(16), ZoneInfo("America/New_York")).astimezone(timezone.utc) for d in days]
    def make(leg, ratios):
        def history(capture, times, prices):
            bars = tuple(replace(capture[0], timestamp=t, open=p, high=p, low=p, close=p)
                         for t,p in zip(times, prices))
            stamp = times[-1]+timedelta(minutes=1)
            return replace(capture, bars=bars, request_dispatched_at_utc=stamp.isoformat(),
                           completed_at_utc=(stamp+timedelta(seconds=1)).isoformat())
        return replace(leg, formation=history(leg.formation, closes[:-2], ratios[:-2]),
                       outcomes=history(leg.outcomes, closes[-2:], ratios[-2:]))
    left = make(candidate.left, [100*exp((1 if i%2 else -1)*.01) for i in range(20)]+[100,100*exp(.03)])
    right = make(candidate.right, [100]*22)
    query = PairSetupRequest(replace(candidate,left=left,right=right), "LOG_RATIO", "SF_ZSCORE_EXTREME")
    signal = assess_pair_setup(query, assessed_at=assessed)
    assert signal.direction == "SHORT_LEFT_LONG_RIGHT"
    assert _process(query, assessed, RunMode.SIM) == []
    assert "method=LOG_RATIO" in capsys.readouterr().out
    for mode in (RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY):
        assert _process(query, assessed, mode) == []
        assert "[PAIRS][SIM_OBSERVATION]" not in capsys.readouterr().out
    malformed = replace(right, outcomes=replace(right.outcomes, dispatched_contract_identity=left.outcomes.contract_identity))
    assert assess_pair_setup(replace(query, pair=replace(query.pair,right=malformed)), assessed_at=assessed) is None
