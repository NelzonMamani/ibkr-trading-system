from dataclasses import replace
from copy import deepcopy
import json

import pytest

from test_ross_watch_chart import BARS, NOW, ROW, build_watch_chart
from src.strategies.ross_momentum.patterns.watch_patterns import review_watch_patterns
from src.strategies.ross_momentum.policy.contextual_selection import replay_watchlist


def sample():
    row = dict(ROW, pct_change=15, scanner_rvol=15, volume=1500000,
               expected_phase_volume=100000, float_shares=1500000, universe_rank=1)
    bars = list(BARS)
    for i in range(-6, -1):
        bars[i] = replace(bars[i], open=2.19, high=2.20, low=2.19+i*.001, close=2.19)
    chart = build_watch_chart(row, bars, as_of=NOW)
    result, = replay_watchlist([row], [], {"TEST": {"acquisition_health": "degraded"}},
                               {"TEST": chart}, as_of=NOW, costs={"TEST": .01})
    return result, chart


def test_watch_review_measures_pattern_without_dispatch(capsys):
    result, chart = sample()
    assert result["technical_review"] and not result["shadow_focus"], result
    original = deepcopy((result, chart))
    capsys.readouterr()
    review = review_watch_patterns(result, chart)
    assert capsys.readouterr().out == ""
    assert original == (result, chart)
    assert review["execution_allowed"] is False
    assert "P_FLAT_TOP_BREAKOUT" in review["detected"], review
    assert any(item["trigger_level"] == 2.20 for item in review["trigger_candidates"]), review
    json.dumps(review, allow_nan=False)


@pytest.mark.parametrize("patch", [
    {"technical_review": False}, {"replay_status": "INVALID_INPUTS"}, {"symbol": "OTHER"},
    {"focused": True}, {"decision": "BLOCKED"}, {"missing": ["rvol", "catalyst"]},
])
def test_watch_replay_cannot_substitute_or_promote(patch):
    result, chart = sample()
    assert review_watch_patterns({**result, **patch}, chart)["trigger_candidates"] == []


def test_watch_source_and_quality_are_mandatory():
    result, chart = sample()
    for changed in (replace(chart, data_quality_flags=["STALE"]),
                    replace(chart, timeframe_provenance={}),
                    replace(chart, candles=chart.candles[:-1])):
        assert review_watch_patterns(result, changed)["detected"] == []


def test_observation_leaves_runtime_detector_output_enabled(capsys):
    from src.setup_engine.registry import build_tradeable_patterns

    result, chart = sample()
    assert "P_CONSOLIDATION_BREAK" in review_watch_patterns(result, chart)["detected"]
    detector, = build_tradeable_patterns(["CONSOLIDATION_BREAKOUT"])
    capsys.readouterr()
    assert detector.evaluate(chart).detected
    assert "[PATTERN] TEST Consolidation Breakout DETECTED" in capsys.readouterr().out


def _modeled(*, patch=None, drop_first=False):
    from datetime import timedelta
    from src.scanner.ross_watch_history import WatchMinute
    row = dict(ROW, vwap=None, con_id=789, pct_change=15, scanner_rvol=15, volume=1500000,
               expected_phase_volume=100000, float_shares=1500000, universe_rank=1)
    row.update(patch or {})
    end = NOW.replace(second=0)
    # Full 60-minute session with a resistance high outside the breakout window.
    bars = [replace(BARS[0], timestamp=end-timedelta(minutes=n)) for n in range(60, 20, -1)] + BARS
    for i in range(-6, -1):
        bars[i] = replace(bars[i], open=2.19, high=2.20, low=2.19+i*.001, close=2.19)
    bars = [WatchMinute(**vars(bar), symbol="TEST", con_id=789, wap=bar.close) for bar in bars]
    if drop_first:
        bars.pop(0)
    chart = build_watch_chart(row, bars, as_of=NOW)
    prior = deepcopy(row)
    result, = replay_watchlist([row], [], {"TEST": {"acquisition_health": "degraded"}},
                               {"TEST": chart}, as_of=NOW)
    assert row == prior and row["vwap"] is None
    return result


def test_measured_session_through_both_cost_models_and_detectors():
    result = _modeled()
    assert result["chart"]["vwap_source"] == "IBKR_TRADES_1M_WAP_RTH"
    assert result["chart"]["vwap"] > 0 and result["above_vwap"]
    assert not result["chart"]["costs_available"] and not result["technical_review"]
    assert result["modeled_review"]["technical_review"]
    assert set(result["cost_scenarios"]) == {"FIXED", "TIERED_FIRST"}
    assert result["modeled_review"]["round_trip_cost"] == max(
        c["round_trip_cost"] for c in result["cost_scenarios"].values())
    assert result["pattern_review"]["cost_basis"] == "OFFLINE_MODEL"
    assert result["pattern_review"]["trigger_candidates"]
    assert not result["pattern_review"]["execution_allowed"]
    assert result["decision"] == "RECOVER_DATA" and not result["focused"]


@pytest.mark.parametrize("kwargs", [
    {"drop_first": True}, {"patch": {"con_id": 790}}, {"patch": {"scanner_rvol": None}},
    {"patch": {"halted": True}}, {"patch": {"bid": None}},
])
def test_modeled_review_cannot_bypass_missing_or_conflicting_evidence(kwargs):
    result = _modeled(**kwargs)
    assert not result["pattern_review"]["trigger_candidates"]
    assert not result["pattern_review"]["execution_allowed"]


def test_summary_distinguishes_modeled_candidates_and_refuses_false_authority():
    from scripts.certification.ross_shadow_summary import summarize
    result = _modeled()

    def report():
        return summarize(["[ROSS][SHADOW_V1] " + json.dumps(result)])

    counts = report()["watch_only_trigger_candidates_by_cost_basis"]
    assert counts["OFFLINE_MODEL"]["P_FLAT_TOP_BREAKOUT"] == 1
    assert not counts["SUPPLIED"] and not report()["watch_only_technical_review_occurrences"]
    result["pattern_review"]["execution_allowed"] = True
    assert report()["errors"] == 1
    result["pattern_review"]["execution_allowed"] = False
    result["cost_scenarios"].pop("FIXED")
    assert report()["errors"] == 1
