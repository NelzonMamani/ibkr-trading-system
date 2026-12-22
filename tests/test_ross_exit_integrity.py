"""Offline timeout evidence is a bid receipt, not a later snapshot timestamp."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.observation_management import compare_exits, manage

START = datetime(2026, 12, 21, 15, 0, 0, 250000, tzinfo=timezone.utc)
STOCK = CandidateIdentity("XYZ", con_id=42, currency="USD")


def quote(request, frozen, bid, received=None):
    at = START + timedelta(seconds=frozen)
    bid_at = START + timedelta(seconds=frozen if received is None else received)
    return at, bid, bid + 1, dict(
        request_id=request, symbol="XYZ", con_id=42,
        frozen_utc=at.isoformat(), bid_received_utc=bid_at.isoformat(),
        ask_received_utc=at.isoformat(), last_trade_epoch=int(at.timestamp()))


class TimeoutIntegrityTest(TestCase):
    def test_predeadline_bid_cannot_price_a_later_timeout(self):
        result = compare_exits(STOCK, [quote(1, 0, 999), quote(2, 120.1, 1005, 119.999)])
        self.assertEqual(result["state"], "INCOMPLETE")
        for outcome in result["outcomes"].values():
            self.assertEqual(outcome["state"], "OPEN_NO_OBSERVED_EXIT")
            self.assertNotIn("exit_id", outcome)

    def test_first_new_bid_priced_once_across_all_policies(self):
        path = [quote(1, 0, 999), quote(2, 120.1, 1005, 119.9),
                quote(3, 121, 997, 120.75), quote(4, 122, 980)]
        result = compare_exits(STOCK, path)
        self.assertEqual(result["state"], "GAPPED")
        for outcome in result["outcomes"].values():
            self.assertEqual((outcome["exit_id"], outcome["exit_reason"]), (3, "TEST_TIMEOUT"))
            self.assertEqual(outcome["gross_cents"], -3)
            self.assertEqual(outcome["timeout_to_bid_s"], .75)
            self.assertEqual(outcome["exit_bid_to_snapshot_s"], .25)
            self.assertFalse(outcome["execution_allowed"])

    def test_deadline_is_inclusive_and_entry_relative(self):
        outcome = manage(STOCK, [quote(1, 0, 999), quote(2, 120.2, 998, 120)])
        self.assertEqual(outcome["exit_reason"], "TEST_TIMEOUT")
        self.assertEqual(outcome["timeout_to_bid_s"], 0)

    def test_stop_and_active_trail_keep_priority_on_delayed_snapshot(self):
        for path, reason in (
            ([quote(1, 0, 999), quote(2, 120.1, 988, 119.9)], "SAMPLED_STOP"),
            ([quote(1, 0, 999), quote(2, 118, 1012), quote(3, 120.1, 1000, 119.9)],
             "TRAILING_STOP")):
            outcome = manage(STOCK, path)
            self.assertEqual(outcome["exit_reason"], reason)
            self.assertNotIn("timeout_to_bid_s", outcome)
