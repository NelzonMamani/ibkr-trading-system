"""P01 price evidence must never grant volume, RVOL, or order authority."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from src.strategies.ross_momentum.observation_selection import select, remember_closes


class PriceReferenceTest(TestCase):
    def setUp(self):
        self.at = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
        self.epoch = int(self.at.timestamp()-120) * 10**9
        self.day = "20261218"
        self.q = dict(symbol="XYZ", con_id=21, request_id=22, rank=1, last=11,
                      frozen_utc=self.clock(0), market_data_type=1, requested_utc=self.clock(-60),
                      market_data_type_received_utc=self.clock(-59), last_received_utc=self.clock(0),
                      last_trade_epoch=int(self.at.timestamp()), last_trade_epoch_received_utc=self.clock(0),
                      raw_volume="1900000", raw_volume_received_utc=self.clock(-3))
        self.e = dict(symbol="XYZ", con_id=21, request_id=22, frozen_utc=self.clock(0),
                      connection_epoch=self.epoch, receipt_ids=dict(daily=23), review_ready=False,
                      quote_valid=False, price_valid=True, volume_status="STALE_OR_INVALID",
                      catalyst={"canonical_revalidation_required": True, "status":"UNKNOWN"})
        self.history = dict(symbol="XYZ", con_id=21, kind="daily", request_id=23, state="COMPLETE",
                            requested_utc=self.clock(-50), ended_utc=self.clock(-48), what="TRADES",
                            use_rth=1, format_date=1, bar_size="1 day", duration="35 D",
                            items=[dict(date=self.day, ohlc=[10]*4, volume=250000, received_utc=self.clock(-49))])

    def clock(self, seconds):
        return (self.at + timedelta(seconds=seconds)).isoformat()

    def review(self, history=None):
        result = select(self.q, self.e, [self.history] if history is None else history, self.day, self.at)
        self.assertNotEqual(result["state"], "SELECTED")
        for key in ("volume", "rvol"):
            self.assertEqual(result["pillars"][key]["status"], "UNKNOWN")
        return result["pillars"]["gain_pct"]

    def cache(self):
        cache = {}
        remember_closes(cache, [self.history], self.day, self.at, self.epoch)
        self.e["receipt_ids"] = {"previous_close": 23}
        return next(iter(cache.values()))

    def test_exact_price_gate(self):
        for price, expected in ((10.9999, "FAIL"), (11, "PASS"), (11.0001, "PASS")):
            self.q["last"] = price
            self.assertEqual(self.review()["status"], expected)

    def test_missing_volume_preserves_last(self):
        del self.q["raw_volume"]
        del self.q["raw_volume_received_utc"]
        self.assertEqual(self.review()["value"], 10)
        self.assertEqual(self.review()["status"], "PASS")

    def test_price_faults_block_gain(self):
        for key, value in (("last_received_utc", self.clock(-1)), ("market_data_type", 3),
                           ("market_data_type_received_utc", self.clock(1)), ("broker_error", 101),
                           ("feed_conflict", True), ("last_trade_epoch_received_utc", self.clock(-2)),
                           ("last_trade_epoch", int(self.at.timestamp())-3), ("last", 0),
                           ("request_id", 9), ("requested_utc", self.clock(1))):
            original = self.q
            self.q = dict(original, **{key:value})
            with self.subTest(key=key):
                self.assertEqual(self.review()["status"], "UNKNOWN")
            self.q = original

    def test_explicit_veto_and_bad_history(self):
        self.e["price_valid"] = False
        self.assertEqual(self.review()["status"], "UNKNOWN")
        self.e["price_valid"] = True
        for key, bad in (("what", "MIDPOINT"), ("use_rth", 0), ("con_id", 43), ("ended_utc", self.clock(1))):
            self.assertEqual(self.review([dict(self.history, **{key:bad})])["status"], "UNKNOWN")

    def test_cached_close_only(self):
        cached = self.cache()
        self.assertNotIn("volume", cached["items"][0])
        self.assertEqual(self.review([cached])["status"], "PASS")
        for key, bad in (("source_epoch", self.epoch+1), ("session_date", "2026-12-22"),
                         ("symbol", "ABC"), ("con_id", 42), ("request_id", 99),
                         ("ended_utc", self.clock(1)), ("use_rth", False)):
            self.assertEqual(self.review([dict(cached, **{key:bad})])["status"], "UNKNOWN")
        self.assertEqual(self.review([cached,cached])["status"], "UNKNOWN")
        self.e["receipt_ids"]["daily"] = 24
        self.assertEqual(self.review([cached])["status"], "UNKNOWN")

    def test_reset_on_reconnect_and_new_day(self):
        for epoch, at in ((self.epoch+1, self.at), (self.epoch,self.at+timedelta(days=1))):
            cache = {}
            remember_closes(cache, [self.history], self.day, self.at, self.epoch)
            self.assertEqual(len(cache),1)
            remember_closes(cache, [], self.day, at, epoch)
            self.assertFalse(cache)
