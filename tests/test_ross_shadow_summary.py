"""Offline summaries keep occurrences, stage counts and symbol counts separate."""
from copy import deepcopy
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


def test_quote_veto_retains_volume_failure_and_isolates_bad_peer(capsys):
    from src.strategies.ross_momentum.policy.contextual_selection import emit_snapshot
    row = dict(symbol="FIX", last_price=2, pct_change=30, volume=1500000,
               scanner_rvol=2973285, expected_phase_volume=21,
               data_quality_flags=["VOLUME_UNIT_UNVERIFIED", "MD_STALE"])
    emit_snapshot([None, row], [], [], {}, mode="READ_ONLY", policy="ROSS_MOMENTUM",
                  strategy="ross_momentum", mock=False)
    lines = capsys.readouterr().out.splitlines()
    result = summarize(lines)
    assert result["errors"] == 1
    assert result["pillar_status"]["rvol"] == {"STALE": 1}
    assert result["volume_issues_by_stage"]["OUTSIDE"] == {"UNVERIFIED_UNITS": 1}
    assert not json.loads(lines[-1][len(PREFIX):])["shadow_focus"]
    assert "volume_issue" not in row


@pytest.mark.parametrize("average, days, expected_issue", [
    (4000, 20, "ROSS_RVOL_ADV20_VALUE_MISMATCH"),
    (400000, 10, "ROSS_RVOL_ADV20_WINDOW_MISMATCH"),
])
def test_selected_adv_mismatch_survives_quote_veto_without_focus_or_mutation(
        average, days, expected_issue, capsys):
    from src.ibkr.sdk_profile import OFFICIAL_SDK_VERSION
    from src.market_data.session_pct_change import compute_phase_aware_rvol
    from src.strategies.ross_momentum.policy.contextual_selection import emit_snapshot

    stamp = "2026-12-15T16:00:00+00:00"
    from datetime import date, timedelta
    scope = dict(con_id=4321, client_id=71, connection_epoch=3, server_version=226,
                 calibration_id="fixture", unit="SHARES")
    identity = dict(symbol="FIX", con_id=4321, sec_type="STK", exchange="SMART",
                    primary_exchange="NASDAQ", trading_class="NMS", currency="USD",
                    local_symbol="FIX")
    history = dict(scope, basis="IBKR_RTH_TRADES_DAILY", request_id=5,
                   average=400000, total_shares=8_000_000,
                   sample_count=20, end_received=True,
                   contract_identity=identity, sdk_distribution=OFFICIAL_SDK_VERSION,
                   request_duration="35 D", request_end="", request_bar_size="1 day",
                   request_what_to_show="TRADES", request_use_rth=1, request_format_date=1,
                   request_keep_up_to_date=False, request_chart_options_empty=True,
                   completed_at_utc=stamp, selected_dates=tuple(
                       (date(2026, 11, 20) + timedelta(days=index)).isoformat()
                       for index in range(20)))
    tick = dict(scope, symbol="FIX", source="IBKR_NATIVE_TICK_SIZE", request_id=8,
                sdk_distribution=OFFICIAL_SDK_VERSION,
                session_basis="IBKR_CURRENT_TRADING_DAY_CUMULATIVE",
                security_type="STK", exchange="SMART", currency="USD", primary_exchange="NASDAQ",
                trading_class="NMS", local_symbol="FIX",
                tick_type=8, market_data_status="LIVE", raw_value=1500000,
                shares=1500000, unit_source="TWS_WATCHLIST_SHARE_COMPARISON",
                scanner_session="RTH_MID", market_timestamp_utc=stamp,
                received_at_utc=stamp)
    phase = compute_phase_aware_rvol(
        session_label="RTH_MID", session_volume=1500000, avg_volume_20d=average)
    row = dict(symbol="FIX", session="RTH_MID", quote_request_id=8, con_id=4321,
               volume_evidence=tick, adv20_volume_basis=history,
               quote_received_at_utc=stamp, data_quality_flags=["MD_STALE"],
               volume=1500000, avg_volume_20d=average,
               average_daily_volume_window_days=days,
               expected_phase_volume=phase.expected_phase_volume,
               scanner_rvol=phase.rvol_phase)
    original = deepcopy(row)

    emit_snapshot([row], [row], [], {}, mode="READ_ONLY", policy="ROSS_MOMENTUM",
                  strategy="ross_momentum", mock=False, cycle=1)
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith(PREFIX)]
    assert len(lines) == 1
    emitted = json.loads(lines[0][len(PREFIX):])
    rvol = emitted["pillars"]["rvol"]
    assert (rvol["status"], rvol["reason"], rvol["volume_issue"]) == (
        "STALE", "MD_STALE", expected_issue)
    assert emitted["decision"] == "RECOVER_DATA" and "rvol" in emitted["missing"]
    assert emitted["watched"] and not emitted["focused"] and not emitted["shadow_focus"]
    assert summarize(lines)["volume_issues_by_stage"]["WATCH_ONLY"] == {expected_issue: 1}
    assert row == original and "volume_issue" not in row


def test_acquisition_and_volume_counts_bounded_and_legacy_safe():
    lines = ["[ROSS][FOCUS][EVAL] acquisition_reason=" + r for r in
             ("partial_or_unknown_source_coverage", "acquisition_unavailable", "PRIVATE")]
    row = json.loads(trace()[len(PREFIX):])
    row["pillars"]["rvol"].update(status="STALE", reason="MD_STALE")
    row["missing"].append("rvol")
    result = summarize(lines + [PREFIX + json.dumps(row)])
    assert result["focus_acquisition_occurrences"] == {
        "partial_or_unknown_source_coverage": 1, "acquisition_unavailable": 1, "OTHER_OR_UNRECORDED": 1}
    assert result["volume_issues_by_stage"]["WATCH_ONLY"] == {"OTHER_OR_UNRECORDED": 1}
    assert "PRIVATE" not in json.dumps(result)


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


ENTRY = "[SCANNER][ENTRY] strategy=ROSS_MOMENTUM"
FOCUS = "[ROSS][FOCUS][SUMMARY] evaluated=3 accepted=1 rejected=1 ranked_out=1"
END = "[SCANNER][SUMMARY] session=PRE candidates=50 survivors=3 watchlist=3"


def test_session_totals_exclude_trailing_scan_and_never_export_raw_values():
    drop = "[SCANNER][DROP] symbol=PRIVATE reason=PRIVATE"
    result = summarize(iter([ENTRY, drop, FOCUS, END, ENTRY, FOCUS, END.replace("PRE", "RTH"), ENTRY, drop]))
    assert result["unpaired_ross_starts"] == 1
    totals = dict(scans=1, candidates=50, watchlist=3, accepted=1, rejected=1, ranked_out=1)
    assert result["paired_scans_by_session"] == {"PRE": dict(totals, scanner_markers_OTHER=1), "RTH": totals}
    assert "PRIVATE" not in json.dumps(result)


@pytest.mark.parametrize("middle", [[], [FOCUS, FOCUS], [FOCUS.replace("accepted=1", "accepted=2")],
    [FOCUS, ENTRY.replace("ROSS_MOMENTUM", "OTHER")], [FOCUS, END.replace("watchlist=3", "watchlist=2")],
    [FOCUS + "bad"], [FOCUS, END.replace("PRE", "PRIVATE")]])
def test_invalid_scan_does_not_borrow_next_summary(middle):
    result = summarize([ENTRY, *middle, END, ENTRY, FOCUS, END])
    assert result["unpaired_ross_starts"] == 1
    assert result["paired_scans_by_session"]["PRE"]["scans"] == 1


def test_stale_boundary_and_focus_markers_stay_separate():
    result = summarize([ENTRY, "[SCANNER][DROP] symbol=X reason=DROP_STALE_MARKET_DATA boundary=shortlist_refresh",
                        "[SCANNER][FOCUS_DROP] symbol=Y reason=DROP_NO_CATALYST", FOCUS, END])
    counts = result["paired_scans_by_session"]["PRE"]
    assert counts["scanner_markers_DROP_STALE_MARKET_DATA"] == counts["focus_markers_DROP_NO_CATALYST"] == 1


@pytest.mark.parametrize("phase", ["RTH_OPEN", "RTH_MID", "RTH_LATE"])
def test_scanner_keeps_intraday_phase_labels(phase):
    result = summarize([ENTRY, FOCUS, END.replace("PRE", phase)])
    assert result["unpaired_ross_starts"] == 0
    assert result["paired_scans_by_session"][phase]["scans"] == 1


def test_distinct_catalyst_drop_counts_in_completed_scan():
    reasons = ["DROP_NO_CATALYST", "DROP_CATALYST_UNKNOWN", "DROP_CATALYST_UNAVAILABLE"]
    markers = [f"[SCANNER][FOCUS_DROP] symbol=X{i} reason={reason}" for i, reason in enumerate(reasons)]
    result = summarize([ENTRY, *markers, "[ROSS][FOCUS][SUMMARY] evaluated=3 accepted=0 rejected=3 ranked_out=0", END])
    counts = result["paired_scans_by_session"]["PRE"]
    assert all(counts[f"focus_markers_{reason}"] == 1 for reason in reasons)


def _technical_trace(**changes):
    data = compare(dict(symbol="PRIVATE", last_price=2, pct_change=15, float_shares=1500000,
                        scanner_rvol=15, expected_phase_volume=100000, volume=1500000,
                        catalyst_status="DATA_UNAVAILABLE", bid=2, ask=2.01, vwap=1.8, universe_rank=1),
                   dict(acquisition_health="degraded"))
    data.update(cycle=1, watched=True, focused=False, replay_status="EVALUATED", technical_review=True,
                chart=dict(trend=True, higher_lows=True, breakout=True, volume_expansion=True, room_after_costs=True))
    data.update(changes)
    return PREFIX + json.dumps(data)


def test_watch_replay_summary_counts_occurrences_and_preserves_legacy_uncertainty():
    legacy = json.loads(trace()[len(PREFIX):])
    legacy.pop("technical_review", None)
    pairs = compare(dict(symbol="PRIVATE", last_price=2, pct_change=15, float_shares=1500000,
                         catalyst_status="DATA_UNAVAILABLE"), {})
    pairs.update(watched=True, focused=False, replay_status="MISSING_INPUTS")
    result = summarize([PREFIX + json.dumps(legacy), PREFIX + json.dumps(pairs),
                        trace(replay_status="INVALID_INPUTS"), trace(replay_status="ERROR"),
                        trace(focused=True), trace(watched=False), _technical_trace(), _technical_trace(),
                        _technical_trace(technical_review=False)])
    assert result["errors"] == 0
    assert result["watch_only_replay_status"] == {
        "NOT_RECORDED": 1, "MISSING_INPUTS": 1, "INVALID_INPUTS": 1, "ERROR": 1, "EVALUATED": 3}
    assert result["watch_only_missing_combinations"] == {"catalyst": 6, "rvol+catalyst": 1}
    assert result["watch_only_technical_review_occurrences"] == 2
    assert "PRIVATE" not in json.dumps(result)
    legacy_only = summarize(["[ROSS][FOCUS][EVAL] symbol=PRIVATE"])
    assert legacy_only["watch_only_replay_status"] == legacy_only["watch_only_missing_combinations"] == {}
    assert legacy_only["watch_only_technical_review_occurrences"] == 0


@pytest.mark.parametrize("line", [
    trace(technical_review=True), trace(replay_status="PRIVATE"), trace(replay_status=None),
    _technical_trace(replay_status="MISSING_INPUTS"), _technical_trace(replay_status="ERROR"),
    _technical_trace(technical_review=1), _technical_trace(focused=True), _technical_trace(leader=False),
    _technical_trace(shadow_focus=True), _technical_trace(chart={}), _technical_trace(decision="BLOCKED"),
    _technical_trace(chart=dict(trend=True, higher_lows=True, breakout=False, volume_expansion=True,
                                room_after_costs=True)),
])
def test_watch_summary_rejects_malformed_evidence_and_keeps_good_peer(line):
    result = summarize([line, _technical_trace()])
    assert result["errors"] == 1
    assert result["watch_only_replay_status"] == {"EVALUATED": 1}
    assert result["watch_only_technical_review_occurrences"] == 1
    assert "PRIVATE" not in json.dumps(result)


def test_symbol_report_is_opt_in_and_does_not_infer_calibration_or_trigger():
    data = json.loads(trace(symbol="TEST", actual_drop="DROP_CATALYST_UNAVAILABLE")[len(PREFIX):])
    data["pillars"]["rvol"].update(status="INVALID", reason="UNVERIFIED_UNITS")
    data["missing"].append("rvol")
    row = PREFIX + json.dumps(data)
    assert "watch_only_evidence_by_symbol" not in summarize([row])
    results = summarize([row, row, trace(symbol="OTHER", focused=True), trace(symbol="bad line")],
                        include_symbols=True)
    by_symbol = results["watch_only_evidence_by_symbol"]
    assert set(by_symbol) == {"TEST"}
    report = by_symbol["TEST"]
    assert report["watch_rows"] == 2 and results["duplicate_cycle_rows"] == 1
    assert report["unverified_volume_units"] == {"NOT_RECORDED": 2}
    assert report["actual_focus_drops"] == {"DROP_CATALYST_UNAVAILABLE": 2}
    assert report["evidence_needed"] == {"VERIFY_SAME_CONTRACT_VOLUME_UNITS": 2,
                                          "CHECK_ISSUER_COVERAGE": 2, "CHECK_COMPLETED_1M_INPUTS": 2}
    assert report["chart_replay"] == report["pattern_review"] == {"NOT_RECORDED": 2}
    assert report["trigger_reviews_by_cost_basis"] == {"SUPPLIED": {}, "OFFLINE_MODEL": {}}


def test_per_symbol_trigger_reviews_separate_costs_and_count_missing_once_per_row():
    from test_ross_watch_patterns import _modeled

    model = _modeled()
    for candidate in model["pattern_review"]["trigger_candidates"]:
        candidate.pop("entry_review", None)
        candidate["trigger_review"] = dict(timeframe="10s", execution_allowed=False, status="MISSING_EVIDENCE")
    supplied = deepcopy(model)
    supplied["pattern_review"]["cost_basis"] = "SUPPLIED"
    supplied["chart"]["room_after_costs"] = True
    supplied["technical_review"] = True
    supplied.pop("modeled_review")
    supplied.pop("cost_scenarios")
    for candidate in supplied["pattern_review"]["trigger_candidates"]:
        candidate["trigger_review"]["status"] = "CONFIRMED"
    lines = [PREFIX + json.dumps(row) for row in (model, supplied)]
    result = summarize(lines, include_symbols=True)
    assert result["errors"] == 0
    report = result["watch_only_evidence_by_symbol"][model["symbol"]]
    n = len(model["pattern_review"]["trigger_candidates"])
    assert report["trigger_reviews_by_cost_basis"] == {
        "OFFLINE_MODEL": {"MISSING_EVIDENCE": n}, "SUPPLIED": {"CONFIRMED": n}}
    assert report["evidence_needed"]["CHECK_10S_TRIGGER_EVIDENCE"] == 1
    assert "CHECK_COMPLETED_1M_INPUTS" not in report["evidence_needed"]
    assert not result["actual_stage"]["FOCUS"]


@pytest.mark.parametrize("change", [{"execution_allowed": True}, {"timeframe": "1m"}, {"status": "FALSE_PASS"}])
def test_trigger_claim_with_unexpected_authority_or_frame_is_rejected(change):
    from test_ross_watch_patterns import _modeled

    row = _modeled()
    row["pattern_review"]["trigger_candidates"][0]["trigger_review"] = {
        "timeframe": "10s", "execution_allowed": False, "status": "BLOCKED", **change}
    result = summarize([PREFIX + json.dumps(row)], include_symbols=True)
    assert result["errors"] == 1 and not result["watch_only_evidence_by_symbol"]


def test_local_cli_opt_in_outputs_only_json_without_configuration(tmp_path):
    import subprocess
    import sys
    from zipfile import ZipFile

    archive = tmp_path / "capture.zip"
    with ZipFile(archive, "w") as out:
        out.writestr("terminal/stdout.log", trace(symbol="TEST"))
    command = [sys.executable, "-m", "scripts.certification.ross_shadow_summary", str(archive)]
    public = subprocess.check_output(command, text=True)
    assert "watch_only_evidence_by_symbol" not in json.loads(public)
    local = subprocess.check_output([*command, "--include-symbols"], text=True)
    assert json.loads(local)["watch_only_evidence_by_symbol"]["TEST"]["watch_rows"] == 1


def test_watch_rows_keep_failed_gain_and_small_baseline_apart_from_missing_data():
    data = json.loads(trace(symbol="TEST")[len(PREFIX):])
    data["pillars"]["rvol"]["baseline_review"] = True
    row = PREFIX + json.dumps(data)
    local = summarize([row], include_symbols=True)["watch_only_evidence_by_symbol"]["TEST"]
    assert local["failed_pillars"] == {"gain": 1}
    assert local["shadow_decisions"] == {data["decision"]: 1}
    assert local["evidence_needed"]["REVIEW_SMALL_RVOL_BASELINE"] == 1
    assert not local["unmet_chart_checks"]
    assert "TEST" not in json.dumps(summarize([row]))


def test_shadow_entry_report_is_local_cost_specific_and_never_grants_authority():
    from test_ross_watch_patterns import _modeled

    model = _modeled()
    candidate = model["pattern_review"]["trigger_candidates"][0]
    candidate["trigger_review"] = dict(timeframe="10s", execution_allowed=False, status="CONFIRMED")
    entry = candidate["entry_review"] = dict(status="SHADOW_ELIGIBLE", execution_allowed=False,
                                            reason="COST_ADJUSTED_ROOM")
    row = PREFIX + json.dumps(model)
    result = summarize([row], include_symbols=True)
    counts = result["watch_only_evidence_by_symbol"][model["symbol"]]["entry_reasons_by_cost_basis"]
    assert counts["OFFLINE_MODEL"]["COST_ADJUSTED_ROOM"] == 1
    assert not counts["SUPPLIED"]
    assert "COST_ADJUSTED_ROOM" not in json.dumps(summarize([row]))
    entry["execution_allowed"] = True
    assert summarize([PREFIX + json.dumps(model)])["errors"] == 1
    entry["execution_allowed"] = False
    candidate["trigger_review"]["status"] = "NOT_CONFIRMED"
    assert summarize([PREFIX + json.dumps(model)])["errors"] == 1
