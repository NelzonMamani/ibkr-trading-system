"""SIM only. Keep decision clocks distinct from frozen snapshot clocks."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.observation_management import compare_exits, manage


STOCK = CandidateIdentity("XYZ", con_id=42, currency="USD")
START = datetime(2026, 12, 21, 15, 0, 0, 250000, tzinfo=timezone.utc)


def sample(second, bid, lag=0):
    at = START + timedelta(seconds=second)
    return at, bid, bid + 1, dict(
        request_id=int(second)+1, symbol="XYZ", con_id=42,
        frozen_utc=at.isoformat(), bid_received_utc=(at-timedelta(seconds=lag)).isoformat(),
        ask_received_utc=at.isoformat(), last_trade_epoch=int(at.timestamp()))


class ExitWindowTest(TestCase):
    def test_existing_target_wins_before_deadline_no_new_trail_after_it(self):
        rows = compare_exits(STOCK, [sample(0, 999), sample(120.1, 1020, .101),
                                     sample(121, 995)])["outcomes"]
        for name in ("FIXED_2R", "BREAKEVEN_2R"):
            self.assertEqual(rows[name]["exit_reason"], "TARGET_2R")
            self.assertEqual(rows[name]["gross_cents"], 20)
        self.assertEqual(rows["TRAIL_1R"]["exit_reason"], "TEST_TIMEOUT")
        self.assertEqual(rows["TRAIL_1R"]["active_stop_cents"], 990)

    def test_timeout_wins_exact_tie_with_target(self):
        rows = compare_exits(STOCK, [sample(0, 999), sample(120.1, 1020, .1)])["outcomes"]
        for row in rows.values():
            self.assertEqual(row["exit_reason"], "TEST_TIMEOUT")
            self.assertEqual(row["timeout_to_bid_s"], 0)

    def test_censored_evidence_never_fills(self):
        for tail, reason in (([], "ENTRY_ONLY"), ([sample(5, 999)], "LAST_SAMPLE_BEFORE_DEADLINE"),
                             ([sample(120.1, 1001, .2)], "AWAITING_POST_DEADLINE_BID")):
            row = manage(STOCK, [sample(0, 999)] + tail)
            self.assertEqual(row["open_reason"], reason)
            self.assertNotIn("gross_cents", row)

    def test_one_fill_when_gap_crosses_both_levels(self):
        row = manage(STOCK, [sample(0, 999), sample(1, 1015), sample(8, 987), sample(9, 986)])
        self.assertTrue(row["crossed_both_stops"])
        self.assertEqual(row["stop_shortfall_cents"], 3)
        self.assertEqual(row["stop_shortfall_r"], .3)
        self.assertEqual(row["below_active_stop_cents"], 18)
        self.assertEqual([e["kind"] for e in row["stop_events"]],
                         ["INITIAL", "TRAIL_RAISED", "SAMPLED_STOP"])
