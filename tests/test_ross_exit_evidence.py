import pytest
from tools.ross.exit_evidence import ExitEvidence


def test_group_policy_rows_and_reject_conflicts():
    audit = ExitEvidence()
    rows = [dict(event_id="one", symbol="AAA", research_only="True", state="GAPPED", policy=k)
            for k in ("FIXED_2R","BREAKEVEN_2R","TRAIL_1R")]
    audit.add("independent_focus_sim.csv", rows*2)
    assert audit.report()["focus_groups"] == {"gapped":1}
    with pytest.raises(ValueError):
        audit.add("independent_focus_sim.csv", [dict(rows[0],state="MATCHED")])


def test_stop_shortfall_dedup_and_gap_boundary():
    audit = ExitEvidence()
    row = dict(symbol="AAA", con_id="41", experiment="E3_DIRECT_SIM", state="FLAT",
               entry_uk="2026-12-23T23:15:23+00:00", exit_reason="TRAILING_STOP",
               exit_stop_cents="354", bid_cents="353", stop_shortfall_cents="1",
               exit_observation_gap_s="2")
    audit.add("engine3_management.csv",[row,row,dict(row,symbol="SPY")])
    assert audit.report()["stops_by_exit_gap"] == {"WITHIN_2S":dict(stops=1,below_stop=1,shortfall_cents=1)}
    assert not audit.report()["execution_allowed"]


def test_legacy_exit_columns_and_current_records():
    audit = ExitEvidence()
    row = dict(symbol="AAA", con_id="41", experiment="E3_DIRECT_SIM", state="FLAT",
               entry_uk="a", exit_reason="SAMPLED_STOP")
    prices = dict(row, entry_uk="b", bid_cents="353", exit_stop_cents="355")
    audit.add("engine3_management.csv", [
        row, prices, dict(prices, entry_uk="c", stop_shortfall_cents="2"),
        dict(prices, entry_uk="d", exit_observation_gap_s="0", stop_shortfall_cents="2")])
    assert audit.report()["stops_by_exit_gap"] == {
        "UNKNOWN": dict(stops=3, unknown_shortfall=1, derived_shortfall=1,
                        below_stop=2, shortfall_cents=4),
        "WITHIN_2S": dict(stops=1, below_stop=1, shortfall_cents=2)}
    audit.add("engine3_management.csv", [dict(prices, entry_uk="e", stop_shortfall_cents="1")])
    with pytest.raises(ValueError, match="mismatch"):
        audit.report()
