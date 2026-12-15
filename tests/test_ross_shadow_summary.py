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


def test_qualification_reasons_are_bounded_and_counted_once_per_row(capsys):
    from src.strategies.ross_momentum.policy.contextual_selection import emit_snapshot
    row = dict(symbol="FIX", session="PRE")
    rejection = dict(reason="event_not_attributed_to_requested_issuer", headline="PRIVATE")
    news = {"FIX": dict(qualification_decisions=[rejection, rejection, dict(reason="PRIVATE")])}
    emit_snapshot([row], [row], [], news, mode="READ_ONLY", policy="ROSS_MOMENTUM",
                  strategy="ross_momentum", mock=False, cycle=1)
    output = capsys.readouterr().out
    assert "PRIVATE" not in output
    result = summarize(output.splitlines())
    assert result["event_reasons_by_stage"]["WATCH_ONLY"] == {
        "event_not_attributed_to_requested_issuer": 1, "OTHER": 1}
    assert summarize([trace()])["event_reasons_by_stage"]["WATCH_ONLY"] == {"NOT_RECORDED": 1}


@pytest.mark.parametrize("reasons", [["PRIVATE"], [], ["OTHER", "OTHER"], ["NO_DECISION", "OTHER"], None])
def test_untrusted_event_fields_are_not_exported(reasons):
    summary = summarize([trace(event_reasons=reasons)])
    assert summary["errors"] == 1 and "PRIVATE" not in json.dumps(summary)


def test_feed_attempts_keep_errors_separate_from_catalyst_decisions():
    prefix = "[NEWS][RETRIEVAL_DIAGNOSTICS] "
    rows = [dict(attempted=True, source_group="ROSS_ISSUER_QUERY", status="available"),
            dict(attempted=True, source_group="FAST_TRADING", failure_code="HTTP_403"),
            dict(attempted=False, source_group="FAST_TRADING", failure_code="HTTP_403"),
            dict(attempted=True, source_group="PRIVATE", failure_code="PRIVATE")]
    output = summarize([prefix + json.dumps(dict(sources=rows)), prefix + "{", trace()])
    assert output["source_attempts"] == {"FAST_TRADING": {"HTTP_403": 1},
                                         "ROSS_ISSUER_QUERY": {"AVAILABLE": 1},
                                         "OTHER": {"OTHER_FAILURE": 1}}
    assert output["news_diagnostic_errors"] == 1 and output["errors"] == 0
    assert "PRIVATE" not in json.dumps(output)
