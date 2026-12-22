"""Offline comparison with an independent longer history receipt."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from src.strategies.ross_momentum.observation_selection import select


class PreferenceTest(TestCase):
    def setUp(self):
        self.at = datetime(2026, 12, 21, 14, 30, tzinfo=timezone.utc)
        stamp = self.at.isoformat()
        identity = dict(symbol="XYZ", con_id=42)
        request = dict(identity, request_id=5, frozen_utc=stamp)
        self.q = dict(request, rank=3, last=5, raw_volume="1000000", requested_utc=stamp,
                      raw_volume_received_utc=stamp, last_trade_epoch=int(self.at.timestamp()),
                      last_trade_epoch_received_utc=stamp)
        days = [self.at.date()-timedelta(days=i) for i in range(1, 90)]
        dates = [d.strftime("%Y%m%d") for d in days if d.weekday() < 5 and d.strftime("%Y%m%d") != "20261126"]
        bars = [dict(date=d, volume=200000 if i < 30 else 400000, ohlc=[4]*4)
                for i, d in enumerate(dates[:50])]
        self.daily = dict(identity, kind="daily", state="COMPLETE", ended_utc=stamp,
                          duration="35 D", bar_size="1 day", use_rth=1, what="TRADES",
                          format_date=1, request_id=7, items=bars[:20])
        self.long = dict(self.daily, duration="3 M", request_id=8,
                         items=[dict(r) for r in bars]+[dict(date="20261221", volume=1)])
        self.e = dict(request, quote_valid=True, review_ready=True, receipt_ids=dict(daily=7, daily_50d=8),
                      catalyst={"status":"ISSUER_EVENT"}, volume_status="TWS_CALIBRATED",
                      volume=1000000, float_status="CORROBORATED", float_shares=500000,
                      rvol_status="VERIFIED", rvol_20d=5, total_shares=4000000,
                      raw_total="4000000", selected_dates=dates[:20])

    def preferences(self):
        row = select(self.q, self.e, [self.daily, self.long], "20261218", self.at)
        self.assertEqual(row["state"], "SELECTED")
        return row["ross_preferences"]

    def test_distinct_lookbacks_do_not_change_authority(self):
        p = self.preferences()
        self.assertFalse(p["execution_allowed"])
        self.assertTrue(p["top_three"] and p["preferred_gain"] and p["preferred_price"])
        self.assertEqual((p["float_band"], p["float_rotation"]), ("LT_1M", 2))
        ratios = p["rvol_by_bars"]
        self.assertEqual(ratios["30"]["ratio"], 5)
        self.assertFalse(ratios["50"]["at_least_5x"])
        self.assertEqual(ratios["50"]["total_shares"], 14000000)

    def test_unusable_supplement_does_not_invalidate_primary(self):
        original = self.long
        rows = original["items"]
        for patch in (dict(con_id=7), dict(ended_utc="2026-12-21T14:30:01Z"),
                      dict(items=rows[1:]), dict(items=rows+[rows[2]]),
                      dict(items=[dict(rows[0], volume=123)]+rows[1:]),
                      dict(items=rows[:49]+rows[50:]), dict(use_rth=0)):
            self.long = dict(original, **patch)
            self.assertIsNone(self.preferences()["rvol_by_bars"])

    def test_legacy_and_unknowns(self):
        self.e["receipt_ids"].pop("daily_50d")
        self.assertIsNone(self.preferences()["rvol_by_bars"])
        self.e.update(float_status="UNKNOWN", volume_status="UNVERIFIED")
        p = select(self.q, self.e, [self.daily], "20261218", self.at)["ross_preferences"]
        self.assertIsNone(p["float_band"])
        self.assertIsNone(p["float_rotation"])
