from dataclasses import replace
from copy import deepcopy
import json

import pytest

from test_ross_watch_chart import BARS, NOW, ROW, build_watch_chart
from src.strategies.ross_momentum.patterns.watch_patterns import review_watch_patterns
from src.strategies.ross_momentum.policy.contextual_selection import replay_watchlist


def sample():
    row = dict(ROW, quote_received_at_utc=NOW, pct_change=15, scanner_rvol=15, volume=1500000,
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


def _execution_review(change=None, *, provenance="READ_ONLY_WATCH_COMPLETED", con_id=789, entry_patch=None):
    from datetime import timedelta
    from src.scanner.ross_watch_history import WatchTenSeconds

    result, chart = sample()
    end = NOW.replace(second=10)
    bars = [WatchTenSeconds(2.28, 2.31, 2.27, 2.30, 50, end - timedelta(seconds=i * 10),
                            symbol="TEST", con_id=789) for i in range(30, 0, -1)]
    if change:
        change(bars)
    chart = replace(chart, timeframe_candles={**chart.timeframe_candles, "10s": tuple(bars)},
                    timeframe_provenance={**chart.timeframe_provenance, "10s": provenance})
    if entry_patch is not None:
        result["chart"].update(entry_patch)
    report = review_watch_patterns(dict(result, con_id=con_id), chart)
    if entry_patch is not None:
        return {item["setup_id"]: item["entry_review"] for item in report["trigger_candidates"]}
    assert report["execution_allowed"] is False
    return {item["setup_id"]: item["trigger_review"] for item in report["trigger_candidates"]}


def test_missing_refinement_is_not_a_trigger():
    rows = sample()[0]["pattern_review"]["trigger_candidates"]
    assert rows and all(c["trigger_review"]["status"] == "MISSING_EVIDENCE" for c in rows)


def test_typed_completed_execution_witnesses_are_observational_only():
    receipts = _execution_review()
    assert receipts["P_FLAT_TOP_BREAKOUT"]["status"] == "CONFIRMED"
    assert receipts["P_CONSOLIDATION_BREAK"]["reason"] == "consolidation_breakout_confirmed"
    assert all(r["execution_allowed"] is False and r["timeframe"] == "10s" for r in receipts.values())


@pytest.mark.parametrize("kwargs,status", [
    ({"provenance": "MISSING"}, "BLOCKED"),
    ({"con_id": 123}, "BLOCKED"),
    ({"con_id": True}, "BLOCKED"),
    ({"change": lambda b: b.pop()}, "MISSING_EVIDENCE"),
    ({"change": lambda b: b.__setitem__(0, replace(b[0], symbol="OTHER"))}, "BLOCKED"),
    ({"change": lambda b: b.__setitem__(0, replace(b[0], con_id=456))}, "BLOCKED"),
    ({"change": lambda b: b.__setitem__(-1, replace(b[-1], timestamp=NOW.replace(second=10)))}, "BLOCKED"),
    ({"change": lambda b: b.__setitem__(-1, replace(b[-1], low=2.1))}, "BLOCKED"),
    ({"change": lambda b: b.__setitem__(-1, replace(b[-1], low=2.19, close=2.19))}, "NOT_CONFIRMED"),
])
def test_unconfirmed_execution_cannot_count_as_trigger(kwargs, status):
    receipts = _execution_review(**kwargs)
    assert receipts and all(r["status"] == status for r in receipts.values())


def test_range_runtime_output_unchanged_unless_observational(capsys):
    from src.strategies.common.triggers.trigger_pullback_variants import _emit

    payload = dict(trigger_state="BLOCKED", trigger_reason="test")
    _emit("RANGE_BREAK", payload)
    assert "[TRIGGER][RANGE_BREAK]" in capsys.readouterr().out
    _emit("RANGE_BREAK", dict(payload, execution_stream={"observation_only": True}))
    assert not capsys.readouterr().out


@pytest.mark.parametrize("patch,reason", [
    ({}, "COST_ADJUSTED_ROOM"),
    ({"ask": 2.55}, "INSUFFICIENT_ROOM"),
    ({"resistance": 2.52}, "INSUFFICIENT_ROOM"),
    ({"ask": 2.18}, "INVALID_ENTRY_GEOMETRY"),
    ({"ask": 2.81}, "INVALID_ENTRY_GEOMETRY"),
    ({"round_trip_cost": .10}, "INSUFFICIENT_ROOM"),
    ({"round_trip_cost": None}, "MISSING_PRICE_OR_COST"),
    ({"ask": True}, "MISSING_PRICE_OR_COST"),
    ({"quote_received_at_utc": None}, "MISSING_PRICE_OR_COST"),
    ({"quote_received_at_utc": NOW.replace(second=9).isoformat()}, "MISSING_PRICE_OR_COST"),
    ({"quote_received_at_utc": NOW.replace(second=13).isoformat()}, "MISSING_PRICE_OR_COST"),
])
def test_shadow_entry_rechecks_room_at_breakout(patch, reason):
    entries = _execution_review(entry_patch=patch)
    status = "SHADOW_ELIGIBLE" if reason == "COST_ADJUSTED_ROOM" else "BLOCKED"
    assert entries and all(item == dict(status=status, reason=reason, execution_allowed=False)
                           for item in entries.values())


def test_shadow_entry_requires_confirmed_trigger():
    rows = sample()[0]["pattern_review"]["trigger_candidates"]
    assert rows and all(c["entry_review"] == dict(status="BLOCKED", reason="TRIGGER_UNCONFIRMED",
                                                  execution_allowed=False) for c in rows)
