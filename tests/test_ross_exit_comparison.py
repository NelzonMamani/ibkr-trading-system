"""Causal spread deterioration trials for read-only Ross recordings."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.observation_management import compare_exits

BASE = datetime(2026, 12, 22, 15, tzinfo=timezone.utc)
STOCK = CandidateIdentity("ABC", con_id=42, currency="USD")


def quote(n, bid=999, ask=1004, stream=1):
    now = BASE + timedelta(seconds=n)
    return now, bid, ask, dict(
        symbol="ABC", con_id=42, request_id=n + 1, frozen_utc=now.isoformat(),
        last_trade_epoch=int(now.timestamp()), stream_id=stream,
        requested_utc=(BASE if stream == 1 else now).isoformat(),
        bid_received_utc=now.isoformat(), ask_received_utc=now.isoformat())


class SpreadTrial(TestCase):
    def trial(self, *samples):
        path = [quote(0, ask=1000), *samples]
        return compare_exits(STOCK, path, include_liquidity=True)["outcomes"]["SPREAD_2R"]

    def test_widening_requires_two_new_pairs(self):
        row = self.trial(quote(1), quote(2, 998, 1003))
        self.assertEqual(row["exit_reason"], "PERSISTENT_WIDE_SPREAD")
        self.assertEqual(row["bid_cents"], 998)
        self.assertEqual(row["gross_cents"], -2)
        self.assertEqual(row["wide_threshold_cents"], 5)
        self.assertFalse(row["execution_allowed"])

    def test_gap_replacement_narrow_or_repeated_ask_reset_confirmation(self):
        repeated = quote(2)
        repeated[3]["ask_received_utc"] = quote(1)[3]["ask_received_utc"]
        for path in ((quote(1), repeated), (quote(1), quote(4)), (quote(1), quote(2, stream=2)),
                     (quote(1), quote(2, ask=1003), quote(3))):
            self.assertEqual(self.trial(*path)["state"], "OPEN_NO_OBSERVED_EXIT")

    def test_protection_target_timeout_precede_wide_spread(self):
        for reason, n, bid in (("SAMPLED_STOP", 2, 989), ("TARGET_2R", 2, 1020),
                               ("TEST_TIMEOUT", 120, 999)):
            row = self.trial(quote(n-1), quote(n, bid, bid+6))
            self.assertEqual(row["exit_reason"], reason)

    def test_legacy_study_unchanged_and_gapped_paths_do_not_establish_returns(self):
        path = [quote(0, ask=1000), quote(5), quote(6), quote(7, bid=985)]
        base = compare_exits(STOCK, path)
        full = compare_exits(STOCK, path, include_liquidity=True)
        self.assertEqual(full["state"], "GAPPED")
        self.assertNotIn("SPREAD_2R", base["outcomes"])
        for name, row in base["outcomes"].items():
            self.assertEqual(row, full["outcomes"][name])
