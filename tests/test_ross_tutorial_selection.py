"""One quote, one daily baseline and optional archived cumulative snapshots."""
from datetime import datetime, timedelta
from hashlib import sha256
from unittest import TestCase
from zoneinfo import ZoneInfo

from src.strategies.ross_momentum.observation_selection import select


class TutorialSelectionTest(TestCase):
    def setUp(self):
        at = self.at = datetime(2026, 3, 20, 10, 0, tzinfo=ZoneInfo("America/New_York"))
        stamp = at.isoformat()
        identity = dict(symbol="XYZ", con_id=42, connection_epoch=71)
        request = dict(identity, request_id=1, frozen_utc=stamp)
        self.q = dict(request, stream_id="33", connection_start_utc=stamp, requested_utc=stamp,
                      market_data_type=1, market_data_type_received_utc=stamp, last=5, rank=1,
                      last_received_utc=stamp, last_trade_epoch=int(at.timestamp()),
                      last_trade_epoch_received_utc=stamp, raw_volume=1000000, raw_volume_received_utc=stamp)
        days = [at-timedelta(days=n) for n in range(1, 29)]
        days = [t for t in days if t.weekday() < 5]
        dates = [t.strftime("%Y%m%d") for t in days]
        rows = [dict(date=d, volume=300000, ohlc=[4]*4, received_utc=stamp) for d in dates]
        rows[0]["volume"] = 80000
        daily = dict(identity, kind="daily", request_id=5, state="COMPLETE", duration="35 D",
                     use_rth=1, format_date=1, what="TRADES", bar_size="1 day",
                     requested_utc=stamp, ended_utc=stamp, items=rows)
        headline = "Example announces reverse stock split"
        issuer = dict(daily, kind="issuer", request_id=6, items=[dict(name="Example", received_utc=stamp)])
        news = dict(daily, kind="news", request_id=7, items=[dict(received_utc=stamp, published_raw=stamp,
                    article_sha256="e"*64, provider="Test", headline=headline,
                    headline_sha256=sha256(headline.encode()).hexdigest())])
        self.context = [daily, issuer, news]
        tick = dict(identity, source="IBKR_NATIVE_TICK_SIZE", sdk_distribution="10.50.2",
                    scanner_session="RTH_OPEN", session_basis="IBKR_CURRENT_TRADING_DAY_CUMULATIVE",
                    security_type="STK", currency="USD", primary_exchange="NASDAQ", market_data_status="LIVE",
                    unit="SHARES", unit_source="TWS_WATCHLIST_SHARE_COMPARISON", share_basis_id="basis1",
                    calibration_id="f"*64, client_id=3, server_version=190, request_id=33, tick_type=8,
                    raw_value=1000000, shares=1000000, received_at_utc=stamp, market_timestamp_utc=stamp)
        self.history = [dict(tick, received_at_utc=t.isoformat(), market_timestamp_utc=t.isoformat(),
                             raw_value=200000, shares=200000) for t in days]
        total = sum(r["volume"] for r in rows)
        self.e = dict(request, quote_valid=True, review_ready=True, receipt_ids=dict(daily=5,issuer=6,news=7),
                      catalyst=dict(status="UNKNOWN", issuer="Example"), volume_status="TWS_CALIBRATED",
                      calibration_id="f"*64, volume=1000000, float_status="CORROBORATED",
                      float_sources=["FINVIZ","STOCKANALYSIS"], float_shares=500000,
                      rvol_status="VERIFIED", rvol_20d=20000000/total, total_shares=total,
                      raw_total=str(total), selected_dates=dates, same_clock=dict(current=tick, history=self.history))

    def compare(self):
        row = select(self.q, self.e, self.context, "20260319", self.at)
        self.assertIn("RVOL_BELOW_5", row["reasons"])
        self.assertNotEqual(row["state"], "SELECTED")
        return row["ross_preferences"]

    def test_clock_distinct_from_daily_and_research_only(self):
        result = self.compare()
        self.assertTrue(result["prior_rth"]["quiet"])
        self.assertEqual(result["corporate_action_mentions"]["reverse_split"], ["e"*64])
        self.assertEqual(result["matched_clock_rvol"]["ratio"], 5)
        self.assertTrue(result["matched_clock_rvol"]["at_least_5x"])
        self.assertFalse(result["execution_allowed"])

    def test_no_substitution_for_unbound_history(self):
        orig = self.history[-1]
        for change in (dict(con_id=23), dict(scanner_session="PRE"), dict(share_basis_id="other"),
                       dict(market_timestamp_utc=self.history[-2]["market_timestamp_utc"])):
            self.history[-1] = dict(orig, **change)
            self.assertIsNone(self.compare()["matched_clock_rvol"])
        self.history[-1] = orig
        self.q["stream_id"] = "35"
        self.assertIsNone(self.compare()["matched_clock_rvol"])

    def test_missing_supplement_or_stale_news(self):
        self.e.pop("same_clock")
        self.context[-1]["items"][0]["published_raw"] = "2026-01-01T15:00:00+00:00"
        p = self.compare()
        self.assertIsNone(p["matched_clock_rvol"])
        self.assertIsNone(p["corporate_action_mentions"])

    def test_clock_csv_distinguishes_daily_failure_from_missing_history(self):
        import csv
        import json
        from src.strategies.ross_momentum.observation_reports import trigger_files
        def sample():
            result = select(self.q, self.e, self.context, "20260319", self.at)
            return json.dumps(dict(result, lane="E1_SELECTION", symbol="XYZ", con_id=42))
        first = sample()
        self.history.pop()
        output = trigger_files(first+"\n"+sample())["engine1_selection.csv"]
        valid, missing = csv.DictReader(output.splitlines())
        self.assertEqual(valid["rvol_status"], "FAIL")
        self.assertEqual(valid["matched_clock_at_least_5x"], "True")
        self.assertEqual(valid["matched_clock_sessions"], "20")
        self.assertEqual(missing["matched_clock_ratio"], "")
