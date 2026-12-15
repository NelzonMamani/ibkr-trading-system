"""Offline summaries keep occurrences, stage counts and symbol counts separate."""
import json

import pytest

from scripts.certification.ross_shadow_summary import summarize
from src.strategies.ross_momentum.policy.contextual_selection import compare

PREFIX = "[ROSS][SHADOW_V1] "


def trace(**changes):
    data = compare(dict(symbol="PRIVATE", last_price=2, pct_change=9, float_shares=1500000,
                        scanner_rvol=15, expected_phase_volume=100000, volume=1500000,
                        catalyst_status="DATA_UNAVAILABLE"), dict(acquisition_health="degraded"))
    data.update(cycle=1, watched=True, focused=False)
    data.update(changes)
    return PREFIX + json.dumps(data)


def test_occurrences_are_separate_from_symbols_and_stages():
    result = summarize([trace(), trace(), trace(cycle=2, focused=True), trace(symbol="OTHER", watched=False)])
    assert result["distinct_symbols"] == result["distinct_cycles"] == 2
    assert result["distinct_cycle_symbols"] == 3 and result["duplicate_cycle_rows"] == 1
    assert result["actual_stage"]["WATCH_ONLY"] == {"RECOVER_DATA": 2}
    assert result["actual_stage"]["FOCUS"] == result["actual_stage"]["OUTSIDE"] == {"RECOVER_DATA": 1}
    assert result["failed"]["gain"] == 4
    assert result["pillar_status"]["catalyst"] == {"UNAVAILABLE": 4}
    assert "PRIVATE" not in json.dumps(result)


@pytest.mark.parametrize("line", [PREFIX + "{", PREFIX + "null", PREFIX + '{"k":1,"k":2}',
    trace(cycle=True), trace(watched=False, focused=True), trace(failed=[]),
    trace(decision="PRIVATE"), "[ROSS][SHADOW_ERROR] ValueError"])
def test_corrupt_rows_never_fall_back_to_legacy_or_hide_later_rows(line):
    result = summarize(["[ROSS][FOCUS][EVAL] symbol=PRIVATE", line])
    assert result["source"] == "SHADOW_V1" and result["decisions"] == {}
    assert result["errors"] == 1
    assert summarize([line, trace()])["decisions"] == {"RECOVER_DATA": 1}
