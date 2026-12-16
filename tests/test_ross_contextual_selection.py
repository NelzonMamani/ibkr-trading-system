from copy import deepcopy
from datetime import datetime, date, timedelta, timezone
import json

import pytest

from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.patterns.pattern_inputs import IndicatorSet, LevelSet, LiquidityContext, PatternInputs
from src.strategies.ross_momentum.policy.contextual_selection import compare, emit_snapshot, replay

ROW = dict(symbol="TEST", last_price=2.28, pct_change=75, scanner_rvol=15, volume=1500000,
           expected_phase_volume=100000, float_shares=1500000, catalyst_status="CONFIRMED",
           vwap=2.1, universe_rank=1, bid=2.27, ask=2.28, prev_close=1.15)
NEWS = dict(acquisition_health="healthy")
NOW = datetime(2026, 12, 14, 14, 12, tzinfo=timezone.utc)
PRIOR = dict(symbol="TEST", date=date(2026, 12, 11), high=1.74, close=1.15, gain_pct=137,
             verified=True, event_at=datetime(2026, 12, 11, 13, 30, tzinfo=timezone.utc))


def snapshot():
    bars = [Candle(2.16, 2.19, 2.1, 2.18, 110, NOW-timedelta(minutes=3)),
            Candle(2.18, 2.20, 2.15, 2.17, 80, NOW-timedelta(minutes=2)),
            Candle(2.20, 2.29, 2.19, 2.28, 300, NOW-timedelta(minutes=1))]
    return PatternInputs("TEST", "1m", bars, None, LevelSet(resistance_levels=(2.65,)),
                         IndicatorSet(ema9=2.2, ema20=2.1), LiquidityContext(.01),
                         timeframe_candles={"1m": bars}, observed_at_utc=NOW)


@pytest.mark.parametrize("name,key,value", [
    ("price", "last_price", 20.01), ("gain", "pct_change", 9.99),
    ("float", "float_shares", 20000001), ("rvol", "scanner_rvol", 4.99),
    ("catalyst", "catalyst_status", "ABSENT")])
def test_one_exception(name, key, value):
    row = dict(ROW, **{key: value})
    if name == "price":
        row.update(bid=20, ask=20.01)
    result = replay(row, NEWS, snapshot(), as_of=NOW, prior=PRIOR, round_trip_cost=.01)
    assert result["failed"] == [name] and result["decision"] == "CONTEXT_WATCH"
    assert result["chart"]["prior_event"]
    assert result["shadow_focus"] == (name != "price")


@pytest.mark.parametrize("patch", [dict(scanner_rvol=None), dict(last_price=True),
    dict(expected_phase_volume=8.61), dict(float_shares=19024), dict(pct_change=float("nan")),
    dict(data_quality_flags=["VOLUME_UNIT_UNVERIFIED"]), dict(price_status="STALE"),
    dict(catalyst_status="DATA_UNAVAILABLE"), dict(pct_change_synthetic=True)])
def test_bad_data(patch):
    result = compare(dict(ROW, **patch), NEWS)
    assert result["decision"] == "RECOVER_DATA" and not result["shadow_focus"]


def test_pre_and_veto():
    row = dict(ROW, expected_phase_volume=354, catalyst_status="DATA_UNAVAILABLE", float_shares=19024)
    assert compare(row, NEWS)["missing"] == ["rvol", "float", "catalyst"]
    assert compare(ROW, dict(NEWS, dilution_flag=True))["decision"] == "BLOCKED"
    assert compare(dict(ROW, halted=True), NEWS)["decision"] == "BLOCKED"
    assert compare(ROW, dict(acquisition_health="degraded"))["decision"] == "RECOVER_DATA"
    assert compare(dict(ROW, scanner_rvol=4, pct_change=9), NEWS)["decision"] == "REJECT"
    assert compare(dict(ROW, scanner_rvol=5, pct_change=10, float_shares=20000000,
                        last_price=1), NEWS)["decision"] == "STRICT_WATCH"


def test_replay_guards():
    row = dict(ROW, catalyst_status="ABSENT")
    for prior in (None, dict(PRIOR, symbol="OTHER"), dict(PRIOR, date=date(2026, 12, 10))):
        assert replay(row, NEWS, snapshot(), prior=prior, as_of=NOW)["decision"] == "NEEDS_CONTEXT"
    assert not replay(row, NEWS, snapshot(), prior=PRIOR, as_of=NOW, round_trip_cost=.10)["shadow_focus"]
    bars = snapshot()
    bars.candles.append(Candle(2, 3, 1, 3, 1000, NOW))
    assert replay(row, NEWS, bars, prior=PRIOR, as_of=NOW)["chart"] is None


@pytest.mark.parametrize("mode,policy,mock", [("LIVE", "ROSS_MOMENTUM", False),
    ("PAPER", "ROSS_MOMENTUM", False), ("READ_ONLY", "OTHER", False),
    ("READ_ONLY", "ROSS_MOMENTUM", True), ("READ_ONLY", "ROSS_MOMENTUM", False)])
def test_trace_only(mode, policy, mock, capsys):
    row = deepcopy(ROW)
    emit_snapshot([row], [row], [], {"TEST": NEWS}, mode=mode, policy=policy,
                  mock=mock, strategy="ross_momentum")
    trace = capsys.readouterr().out
    assert row == ROW
    if mode == "READ_ONLY" and policy == "ROSS_MOMENTUM" and not mock:
        result = json.loads(trace.split(" ", 1)[1])
        assert result["watched"] and not result["focused"] and not result["shadow_focus"]
    else:
        assert not trace


@pytest.mark.parametrize("patch", [dict(pct_change=-2), dict(scanner_rvol=.2),
                                   dict(float_shares=150000000), dict(last_price=80)])
def test_extreme_deviation_is_not_marginal(patch):
    assert compare(dict(ROW, **patch), NEWS)["decision"] == "REJECT"


def test_summary_separates_historical_data_and_current_trace():
    from scripts.certification.ross_shadow_summary import summarize
    old = "[ROSS][FOCUS][EVAL] symbol=TEST price=2.28 pct_change=75 float=1500000 catalyst_status=DATA_UNAVAILABLE"
    current = "[ROSS][SHADOW_V1] " + json.dumps(compare(ROW, NEWS))
    assert summarize([old])["decisions"] == {"RECOVER_DATA": 1}
    assert summarize([old, current])["decisions"] == {"STRICT_WATCH": 1}
    assert summarize([])["source"] == "NO_ROWS"


@pytest.mark.parametrize("patch,extra,cost,expected", [
    ({}, {}, .01, True),
    ({"scanner_rvol": None}, {}, .01, False),
    ({"scanner_rvol": 4.99}, {}, .01, False),
    ({"float_shares": None}, {}, .01, False),
    ({"universe_rank": 4}, {}, .01, False),
    ({"vwap": 2.3}, {}, .01, False),
    ({"ask": 2.4}, {}, .01, False),
    ({"halted": True}, {}, .01, False),
    ({"ssr": True}, {}, .01, False),
    ({}, {"adverse": True}, .01, False),
    ({}, {"dilution_flag": True}, .01, False),
    ({}, {"news_diagnostic_status": "stale_news"}, .01, False),
    ({}, {}, None, False),
    ({}, {}, .15, False),
])
def test_unresolved_catalyst_review_is_replay_only(patch, extra, cost, expected):
    row = {**ROW, "catalyst_status": "DATA_UNAVAILABLE", **patch}
    news = {"acquisition_health": "degraded", **extra}
    result = replay(row, news, snapshot(), as_of=NOW, round_trip_cost=cost)
    assert result["technical_review"] is expected
    assert result["shadow_focus"] is False
    assert result["decision"] in ("RECOVER_DATA", "BLOCKED")
    assert result["pillars"]["catalyst"]["status"] == "UNAVAILABLE"
    assert compare(row, news)["technical_review"] is False
