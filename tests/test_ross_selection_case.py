"""Four-of-five research separates a scoped empty query from missing news."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from src.strategies.ross_momentum.observation_selection import select


class SelectionCase(TestCase):
    def setUp(self):
        self.at = datetime(2026, 12, 21, 14, 30, tzinfo=timezone.utc)
        identity = dict(symbol="XYZ", con_id=42, connection_epoch=7)
        request = dict(identity, request_id=1, frozen_utc=self.time(0))
        self.quote = dict(request, rank=1, last=5, connection_start_utc=self.time(-200))
        self.fact = dict(request, quote_valid=True, review_ready=False, receipt_ids={"daily": 5},
                         catalyst={"status": "UNKNOWN"}, volume_status="TWS_CALIBRATED",
                         volume=1000000, float_status="CORROBORATED", float_shares=800000,
                         rvol_status="VERIFIED", rvol_20d=45)
        self.daily = dict(identity, request_id=5, kind="daily", state="COMPLETE",
                          requested_utc=self.time(-20), ended_utc=self.time(-10),
                          items=[dict(date="20261218", ohlc=[4]*4, received_utc=self.time(-15))])
        self.empty = dict(identity, request_id=6, kind="news", state="EMPTY", items=[],
                          requested_utc=self.time(-10), ended_utc=self.time(-5))

    def time(self, seconds):
        return (self.at + timedelta(seconds=seconds)).isoformat()

    def decision(self, *receipts):
        return select(self.quote, self.fact, [self.daily, *receipts], "20261218", self.at)

    def test_empty_receipt_is_never_a_catalyst_or_entry(self):
        row = self.decision(self.empty)
        study = row["ross_preferences"]["four_of_five"]
        self.assertEqual(study["coverage"], "EMPTY_QUERY")
        self.assertEqual(study["empty_receipt"]["age_seconds"], 5)
        self.assertIn("preferred_gain", study["supporting_context"])
        self.assertFalse(study["execution_allowed"])
        self.assertEqual(row["state"], "SELECTION_EVIDENCE_MISSING")
        self.assertEqual(row["pillars"]["catalyst"]["status"], "UNKNOWN")

    def test_missing_failed_or_mismatched_data_is_unknown(self):
        for patch in (dict(state="TIMEOUT"), dict(state="NO_PROVIDER"), dict(items=[{}]),
                      dict(ended_utc=self.time(1)), dict(connection_epoch=8), dict(con_id=43)):
            row = self.decision(dict(self.empty, **patch))
            self.assertEqual(row["ross_preferences"]["four_of_five"]["coverage"], "UNKNOWN")
        pending = dict(self.empty, request_id=8, state="PENDING", requested_utc=self.time(-2))
        for receipts in ([], [self.empty, pending], [self.empty, self.empty]):
            study = self.decision(*receipts)["ross_preferences"]["four_of_five"]
            self.assertEqual(study["coverage"], "UNKNOWN")

    def test_veto_or_weak_pillar_is_not_the_missing_catalyst_case(self):
        baseline = self.fact
        for patch in (dict(catalyst={"status": "VETO"}), dict(float_status="UNKNOWN"),
                      dict(volume=999999), dict(rvol_20d=4)):
            self.fact = dict(baseline, **patch)
            self.assertNotIn("four_of_five", self.decision(self.empty)["ross_preferences"])
