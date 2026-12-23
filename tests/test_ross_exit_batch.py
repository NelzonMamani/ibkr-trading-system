"""SIM coverage cannot become continuous again after a mid-trade reconnect."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.observation_management import compare_exits, manage
from src.strategies.ross_momentum.observation_reports import exit_review

STOCK = CandidateIdentity("XYZ", con_id=42, currency="USD")
START = datetime(2026, 12, 21, 15, 0, 0, 250000, tzinfo=timezone.utc)


def quote(second, bid, connection):
    at = START + timedelta(seconds=second)
    connected = START + timedelta(seconds=connection - 1.5)
    return at, bid, bid + 1, dict(
        request_id=second + 1, symbol="XYZ", con_id=42,
        connection_epoch=connection, connection_start_utc=connected.isoformat(),
        frozen_utc=at.isoformat(), bid_received_utc=at.isoformat(),
        ask_received_utc=at.isoformat(), last_trade_epoch=int(at.timestamp()))


class ReconnectCoverageTest(TestCase):
    def test_stop_after_quiet_recovery_quote_preserves_coverage_warning(self):
        for connections in ((1, 2, 2, 2), (1, 2, 3, 3)):
            path = [quote(i, bid, connections[i]) for i, bid in enumerate((999, 1000, 999, 990))]
            comparison = compare_exits(STOCK, path)
            self.assertEqual(comparison["state"], "GAPPED")
            for row in comparison["outcomes"].values():
                self.assertEqual(row["missing_observation_seconds"], 0)
                self.assertEqual(row["reconnect_count"], connections[-1] - 1)
                self.assertTrue(row["exit_after_reconnect"])
                self.assertFalse(row["exit_on_reconnect"])
                legacy = dict(row, exit_after_reconnect=False)
                legacy.pop("exit_on_reconnect")
                self.assertEqual(exit_review(legacy)[-1], "COVERAGE_GAP")
                self.assertEqual(row["exit_id"], 4)
                self.assertEqual(exit_review(row), (10, -1, 0, "COVERAGE_GAP"))

    def test_continuous_exit_is_observed(self):
        row = manage(STOCK, [quote(0, 999, 1), quote(1, 999, 1), quote(2, 990, 1)])
        self.assertFalse(row["exit_after_reconnect"])
        self.assertEqual(exit_review(row)[-1], "OBSERVED")

    def test_unresolved_position_never_reports_an_exit(self):
        row = manage(STOCK, [quote(0, 999, 1), quote(1, 999, 2)])
        self.assertEqual(row["reconnect_count"], 1)
        self.assertFalse(row["exit_after_reconnect"])
        self.assertEqual(exit_review(row)[-1], "UNRESOLVED")


def test_restart_gaps_remain_visible_even_with_recent_exit_samples():
    row = manage(STOCK, [quote(0, 999, 1), quote(1, 999, 1), quote(2, 990, 1)])
    for gap, last in [(3.005, .991), (6.002, 1.011)]:
        row.update(max_observation_gap_s=gap, exit_observation_gap_s=last)
        assert exit_review(row)[-1].endswith("PATH_GAP_GT_2S")
    row.update(max_observation_gap_s=60.012, exit_observation_gap_s=15.992)
    assert exit_review(row)[-1].endswith("EXIT_GAP_GT_2S")
