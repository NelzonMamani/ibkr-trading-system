"""A changed SIM subscription may execute a stop but cannot prove continuous coverage."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.observation_management import compare_exits, manage

START = datetime(2026, 12, 22, 15, tzinfo=timezone.utc)
STOCK = CandidateIdentity("XYZ", con_id=42, currency="USD")


def sample(second, bid, stream=71, requested=0, epoch=10):
    at = START + timedelta(seconds=second)
    receipt = at.isoformat()
    return at, bid, bid + 1, dict(
        request_id=second + 1, symbol="XYZ", con_id=42, stream_id=stream,
        connection_epoch=epoch, connection_start_utc=START.isoformat(),
        requested_utc=(START + timedelta(seconds=requested)).isoformat(),
        frozen_utc=receipt, bid_received_utc=receipt, ask_received_utc=receipt,
        last_trade_epoch=int(at.timestamp()))


class PositionReceiptTest(TestCase):
    def test_replaced_subscription_does_not_establish_continuous_coverage(self):
        result = compare_exits(STOCK, [sample(0, 999), sample(1, 999, 72, .5),
                                      sample(2, 985, "72", .5)])
        self.assertEqual(result["state"], "GAPPED")
        for row in result["outcomes"].values():
            self.assertEqual(row["exit_reason"], "SAMPLED_STOP")
            self.assertEqual(row["bid_cents"], 985)
            self.assertEqual(row["missing_observation_seconds"], 0)
            self.assertEqual(row["resubscription_count"], 1)
            self.assertEqual(row["reconnect_count"], 0)
            self.assertNotIn("observed_mfe_r", row)

    def test_progress_after_resubscription_is_gapped(self):
        path = [sample(0, 999)] + [sample(s, 999, 72, .5) for s in range(1, 61)]
        result = manage(STOCK, path)
        for seconds in ("30", "60"):
            self.assertEqual(result["progress_seconds"][seconds]["status"], "GAPPED")

    def test_equivalent_csv_stream_or_rejected_replacement_never_counts(self):
        result = compare_exits(STOCK, [sample(0, 999), sample(1, 970, 70, .5),
                                      sample(1, 985, "71")])
        self.assertEqual(result["state"], "MATCHED")
        for row in result["outcomes"].values():
            self.assertEqual(row["bid_cents"], 985)
            self.assertEqual(row["resubscription_count"], 0)

    def test_reconnect_is_counted_separately(self):
        resumed = sample(1, 980, 10, .5, epoch=11)
        resumed[3]["connection_start_utc"] = resumed[3]["requested_utc"]
        result = manage(STOCK, [sample(0, 999), resumed])
        self.assertEqual(result["reconnect_count"], 1)
        self.assertEqual(result["resubscription_count"], 0)
