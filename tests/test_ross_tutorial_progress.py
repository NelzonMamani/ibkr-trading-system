"""No orders. Measure observation timing separately from simulated holding duration."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.observation_management import manage, minute_macd

NOW = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
STOCK = CandidateIdentity("XYZ", con_id=42, currency="USD")


def bar(offset, price):
    return Candle(price, price, price, price, 100, NOW + timedelta(minutes=offset))


def quote(t, bid, rid=None):
    at = NOW + timedelta(seconds=t)
    return (at, bid, bid+1, dict(
        symbol="XYZ", con_id=42, request_id=rid or int(t)+1, frozen_utc=at.isoformat(),
        bid_received_utc=at.isoformat(), ask_received_utc=at.isoformat(),
        last_trade_epoch=int(at.timestamp())))


class TutorialTest(TestCase):
    def test_cross_needs_a_previous_warm_signal(self):
        bars = [bar(i, 12) for i in range(-35, -1)] + [bar(-1, 11)]
        row = minute_macd(bars, NOW+timedelta(seconds=45))
        self.assertEqual(row["signal_cross"], "BEARISH")
        self.assertFalse(row["above_signal"])
        self.assertIsNone(minute_macd(bars[1:], NOW)["signal_cross"])
        self.assertEqual(minute_macd(bars[2:], NOW)["status"], "UNAVAILABLE")

    def test_positive_line_can_cross_bearish(self):
        bars = [bar(i, 40+i) for i in range(-35, -1)] + [bar(-1, 20)]
        row = minute_macd(bars, NOW)
        self.assertTrue(row["above_zero"])
        self.assertFalse(row["above_signal"])
        self.assertEqual(row["signal_cross"], "BEARISH")
        self.assertFalse(row["execution_allowed"])

    def test_gap_or_inflight_bar_withholds_measurement(self):
        bars = [bar(i, 10) for i in range(-40, 0)]
        for sample in (bars[:-1], bars+[bar(0,100)], bars[:-4]+bars[-3:]):
            self.assertEqual(minute_macd(sample, NOW)["status"], "UNAVAILABLE")

    def test_progress_is_not_a_timer_exit(self):
        path = [quote(i, 999 if i < 37 else 1001) for i in range(61)]
        path.insert(1, quote(1, 1100, rid=1))
        row = manage(STOCK, path)
        p = row["progress_seconds"]
        self.assertEqual(row["state"], "OPEN_NO_OBSERVED_EXIT")
        self.assertEqual(p["30"]["status"], "MEASURED")
        self.assertNotIn("first_favourable_s", p["30"])
        self.assertEqual(p["60"]["first_favourable_s"], 37)
        self.assertEqual(p["60"]["last_r"], .1)

    def test_gapped_and_early_exit_never_claim_full_observation(self):
        p = manage(STOCK, [quote(0,999), quote(31,1003), quote(33,988)])["progress_seconds"]
        self.assertEqual(p["30"], dict(status="GAPPED"))
        self.assertEqual(p["60"]["status"], "CENSORED")

    def test_fractional_seconds_no_future_bid(self):
        path = [quote(i, 999) for i in range(30)] + [quote(30.2,1005)]
        row = manage(STOCK, path)["progress_seconds"]["30"]
        self.assertEqual(row["last_s"], 29)
        self.assertEqual(row["peak_bid_cents"], 999)

    def test_multiple_reconnects_reused_ids_and_delayed_stop_callbacks(self):
        from src.strategies.ross_momentum.observation_management import compare_exits

        def received(t, bid, epoch, start):
            tick = quote(t, bid, rid=1)
            clock = (NOW + timedelta(seconds=start)).isoformat()
            tick[3].update(connection_epoch=epoch, connection_start_utc=clock,
                           requested_utc=clock, stream_id=7)
            return tick

        path = [received(0, 999, 71, -1), received(2, 1002, 72, 1),
                received(3, 980, 71, -1), received(4, 985, 73, 3),
                received(5, 979, 72, 1)]
        # Make the late old-feed callback unique even within its original epoch.
        path[2][3]["request_id"] = 2
        result = compare_exits(STOCK, path)
        self.assertEqual(result["state"], "GAPPED")
        for outcome in result["outcomes"].values():
            self.assertEqual(outcome["reconnect_count"], 2)
            self.assertEqual(outcome["valid_observations"], 3)
            self.assertEqual(outcome["last_connection_epoch"], 73)
            self.assertEqual(outcome["exit_reason"], "SAMPLED_STOP")
            self.assertEqual(outcome["stop_shortfall_cents"], 5)
            self.assertEqual(outcome["bid_cents"], 985)
            self.assertEqual(outcome["state"], "FLAT")
            self.assertFalse(outcome["execution_allowed"])
