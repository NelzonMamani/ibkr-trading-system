"""Synthetic one-second observations of a single calibrated subscription."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from hashlib import sha256

from src.strategies.ross_momentum.observation_selection import RotationStudy, select


class RotationTest(TestCase):
    def setUp(self):
        self.study = RotationStudy()
        self.start = datetime(2026, 12, 21, 14, 30, tzinfo=timezone.utc)
        days = [self.start.date()-timedelta(days=i) for i in range(1, 40)]
        self.dates = [d.strftime("%Y%m%d") for d in days if d.weekday() < 5 and d.strftime("%Y%m%d") != "20261126"][:20]

    def sample(self, second, volume=1000000, stream="33", **updates):
        at = self.start + timedelta(seconds=second)
        when = at.isoformat()
        identity = dict(symbol="XYZ", con_id=42, connection_epoch=71)
        request = dict(identity, request_id=20+second, frozen_utc=when)
        def time(n):
            return (self.start + timedelta(seconds=n)).isoformat()
        q = dict(request, stream_id=stream, connection_start_utc=time(-50), requested_utc=time(-5),
                 market_data_type=1, market_data_type_received_utc=time(-4), last=5, rank=1,
                 last_received_utc=when, last_trade_epoch=int(at.timestamp()),
                 last_trade_epoch_received_utc=when, raw_volume=volume, raw_volume_received_utc=when)
        daily = dict(identity, kind="daily", request_id=5, state="COMPLETE", duration="35 D",
                     use_rth=1, format_date=1, what="TRADES", bar_size="1 day",
                     requested_utc=time(-20), ended_utc=time(-10),
                     items=[dict(date=d, volume=200000, ohlc=[4]*4, received_utc=time(-15)) for d in self.dates])
        e = dict(request, quote_valid=True, review_ready=True, receipt_ids={"daily": 5},
                 catalyst={"status":"ISSUER_EVENT"}, volume_status="TWS_CALIBRATED",
                 calibration_id="f"*64, volume=volume, float_status="CORROBORATED",
                 float_sources=["FINVIZ", "STOCKANALYSIS"], float_shares=500000,
                 rvol_status="VERIFIED", rvol_20d=volume/200000, total_shares=4000000,
                 raw_total="4000000", selected_dates=self.dates)
        headline = "Example wins contract"
        issuer = dict(identity, kind="issuer", request_id=6, state="COMPLETE", requested_utc=time(-20),
                      ended_utc=time(-10), items=[dict(name="Example", received_utc=time(-15))])
        news = dict(issuer, kind="news", request_id=7, items=[dict(received_utc=time(-15),
                    published_raw=time(-25), article_sha256="e"*64, provider="Testing", headline=headline,
                    headline_sha256=sha256(headline.encode()).hexdigest())])
        e["receipt_ids"].update(issuer=6, news=7)
        e["catalyst"].update(issuer="Example", article_ids=["e"*64])
        e.update(updates)
        row = select(q, e, [daily, issuer, news], "20261218", at, rotation=self.study)
        return row["ross_preferences"]["rotation_velocity"]

    def test_rate_and_zero(self):
        self.assertEqual(self.sample(0)["status"], "BASELINE")
        row = self.sample(1, 1050000)
        self.assertEqual(row["rotations_per_second"], 0.1)
        self.assertFalse(row["execution_allowed"])
        self.assertEqual(self.sample(2, 1050000)["delta_shares"], 0)

    def test_scope_and_unselected(self):
        self.sample(0)
        self.assertEqual(self.sample(1, stream="34")["status"], "BASELINE")
        self.assertEqual(self.sample(2, con_id=4)["status"], "UNAVAILABLE")
        self.assertEqual(self.sample(3)["status"], "BASELINE")
        self.assertEqual(self.sample(4, float_shares=1000000)["status"], "BASELINE")
        self.assertEqual(self.sample(5, review_ready=False)["status"], "UNAVAILABLE")

    def test_reset_gap_and_boundary(self):
        self.sample(-1)
        self.assertEqual(self.sample(0)["status"], "BASELINE")
        self.assertEqual(self.sample(2, 1200000)["status"], "GAP")
        self.assertEqual(self.sample(3)["status"], "RESET")
        self.assertEqual(self.sample(4)["status"], "BASELINE")
