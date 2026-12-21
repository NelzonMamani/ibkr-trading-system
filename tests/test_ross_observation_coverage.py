"""Zero captured triggers must not imply every contract was evaluated."""
import csv
import io
import json
from unittest import TestCase

from src.strategies.ross_momentum.observation_reports import trigger_files


def render(*rows):
    reports = trigger_files("\n".join(json.dumps(dict({"symbol": "XYZ", "con_id": 42}, **row))
                                       for row in rows))
    return (list(csv.DictReader(io.StringIO(reports["engine2_coverage.csv"]))),
            json.loads(reports["engine2_summary.json"]))


class CoverageTest(TestCase):
    def test_blank_sweep_differs_from_measured_zero_and_blocked(self):
        rows, summary = render(
            dict(lane="E1_SELECTION", state="SELECTED"),
            dict(con_id=43, lane="E2_SYMBOL", state="NO_COMPLETE_HISTORY_PAIR"),
            dict(con_id=43, lane="E2_COVERAGE", state="MEASURED", evaluated_closes=0, failed_attempts=0),
            dict(con_id=44, lane="E2_SYMBOL", state="HISTORY_OR_REGISTRY_BLOCK"),
            dict(con_id=45, lane="E2_SYMBOL", state="EVALUATED", risk_off=["EXHAUSTION"]),
            dict(con_id=45, lane="E1_E2_E3_SHADOW", state="NO_FRESH_COMPLETE_QUOTE"))
        self.assertEqual([row["coverage"] for row in rows], [
            "NO_EVALUATION_RECORDED", "NO_COMPLETE_HISTORY_PAIR", "BLOCKED", "INDEPENDENT_EVALUATED"])
        self.assertEqual([row["historical_closes"] for row in rows], ["", "0", "", ""])
        self.assertEqual(rows[-1]["risk_off_detectors"], "EXHAUSTION")
        self.assertIn("NO_FRESH_COMPLETE_QUOTE", rows[-1]["warnings"])
        self.assertEqual(summary["trigger_count"], 0)
        self.assertEqual(sum(summary["coverage_by_contract_status"].values()), 4)

    def test_shared_event_is_not_counted_twice(self):
        event = dict(lane="E2_TRIGGER", state="TRIGGERED", event_id="e", family="ABCD",
                     bar_close_utc="2026-12-21T14:35:00Z", decision_utc="2026-12-21T14:35:01Z")
        rows, summary = render(dict(event, source="E2_SYMBOL"), dict(event, source="E2_SYMBOL"),
                               dict(event, source="E2_HISTORICAL_ONLY"))
        row, = rows
        self.assertEqual([row[k] for k in ("unique_triggers", "independent_triggers",
                                          "historical_triggers", "conditional_triggers")],
                         ["1", "1", "1", "0"])
        self.assertEqual(summary["trigger_count"], 1)

    def test_partial_history_and_conditional_only(self):
        rows, _ = render(
            dict(lane="E2_COVERAGE", state="MEASURED", evaluated_closes=4, failed_attempts=2),
            dict(lane="E2_COVERAGE", state="INCOMPLETE"),
            dict(con_id=43, lane="E1_E2_E3_SHADOW", state="RISK_OFF", patterns=[]))
        self.assertEqual(rows[0]["coverage"], "HISTORICAL_EVALUATED")
        self.assertEqual(rows[0]["failed_close_attempts"], "2")
        self.assertIn("INCOMPLETE_SWEEP", rows[0]["warnings"])
        self.assertEqual(rows[1]["coverage"], "CONDITIONAL_ONLY")
        self.assertIn("RISK_OFF_VETO", rows[1]["warnings"])
        self.assertEqual(render()[0], [])
