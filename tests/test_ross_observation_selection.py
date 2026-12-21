"""Independent point-in-time P01 observer fixtures."""
from datetime import datetime, timezone
import json
from unittest import TestCase

from src.strategies.ross_momentum.observation_selection import select


class SelectionTest(TestCase):
    def setUp(self):
        self.at = datetime(2026, 12, 21, 14, 30, tzinfo=timezone.utc)
        self.quote = dict(symbol="XYZ", con_id=42, request_id=5, frozen_utc=self.at.isoformat(),
                          rank=50, last=11)
        self.facts = dict(self.quote, quote_valid=True, review_ready=True, receipt_ids={"daily": 7},
                          catalyst={"status":"ISSUER_EVENT"}, volume_status="TWS_CALIBRATED",
                          volume=1000000, float_status="CORROBORATED", float_shares=20000000,
                          rvol_status="VERIFIED", rvol_20d=5)
        self.daily = dict(kind="daily", symbol="XYZ", con_id=42, request_id=7, state="COMPLETE",
                          ended_utc=self.at.isoformat(), items=[dict(date="20261218", ohlc=[10]*4)])

    def evaluate(self):
        result = select(self.quote, self.facts, [self.daily], "20261218", self.at)
        json.dumps(result, allow_nan=False)
        return result

    def test_inclusive_boundaries_and_pre_volume(self):
        self.assertEqual(self.evaluate()["state"], "SELECTED")
        self.facts["volume"] = 100000
        self.assertEqual(self.evaluate()["state"], "SELECTION_THRESHOLDS")
        self.at = self.at.replace(minute=29)
        self.daily["ended_utc"] = self.quote["frozen_utc"] = self.facts["frozen_utc"] = self.at.isoformat()
        self.assertEqual(self.evaluate()["state"], "SELECTED")

    def test_missing_and_failed_pillars_are_reported_together(self):
        self.facts.update(catalyst={"status":"UNKNOWN"}, rvol_20d=4.99, float_shares=20000001)
        self.quote["last"] = 10.99
        row = self.evaluate()
        self.assertEqual(row["state"], "SELECTION_EVIDENCE_MISSING")
        self.assertEqual(row["pillars"]["catalyst"]["status"], "UNKNOWN")
        self.assertEqual(row["pillars"]["price"]["status"], "PASS")
        self.assertTrue(all(row["pillars"][name]["status"]=="FAIL"
                            for name in ("float_shares","gain_pct","rvol")))
        self.facts["catalyst"]["status"] = "VETO"
        self.assertIn("CATALYST_VETO", self.evaluate()["reasons"])

    def test_stale_mismatched_and_nonfinite_inputs_are_blocked(self):
        for changes in (dict(request_id=6), dict(con_id=43), dict(frozen_utc="bad"),
                        dict(float_shares=True), dict(volume=float("inf")), dict(rvol_20d=float("nan"))):
            original = self.facts.copy()
            self.facts.update(changes)
            self.assertEqual(self.evaluate()["state"], "SELECTION_EVIDENCE_MISSING")
            self.facts = original

    def test_duplicate_or_future_close_rejected(self):
        self.daily["items"] *= 2
        self.assertIn("PREVIOUS_CLOSE_UNVERIFIED", self.evaluate()["reasons"])
        self.daily["items"].pop()
        self.daily["ended_utc"] = self.at.replace(second=1).isoformat()
        self.assertIn("PREVIOUS_CLOSE_UNVERIFIED", self.evaluate()["reasons"])

    def test_unranked_pin_preserves_pillar_details(self):
        self.quote["rank"] = None
        row = self.evaluate()
        self.assertEqual(row["state"], "OUTSIDE_SCANNER")
        self.assertEqual(row["gain_pct"], 10)
        self.assertTrue(all(p["status"]=="PASS" for p in row["pillars"].values()))

    def test_verified_rvol_checks_exact_total_when_available(self):
        volume = 10**16
        self.facts.update(volume=volume, total_shares=4 * volume)
        self.assertEqual(self.evaluate()["state"], "SELECTED")
        self.facts["total_shares"] += 1
        self.assertEqual(volume * 20 / self.facts["total_shares"], 5.0)
        self.assertIn("RVOL_BELOW_5", self.evaluate()["reasons"])
        for invalid in (True, None, 0, -1, 4 * volume + 10000):
            self.facts["total_shares"] = invalid
            self.assertIn("RVOL_UNVERIFIED", self.evaluate()["reasons"])

    def test_close_requires_unambiguous_receipt_and_valid_ohlc(self):
        conflict = dict(self.daily, symbol="OTHER", con_id=43)
        row = select(self.quote, self.facts, [self.daily, conflict], "20261218", self.at)
        self.assertIn("PREVIOUS_CLOSE_UNVERIFIED", row["reasons"])
        for bad in ([10, 9, 8, 10], [10, 12, 11, 10], [10, float("nan"), 8, 10]):
            self.daily["items"][0]["ohlc"] = bad
            self.assertIn("PREVIOUS_CLOSE_UNVERIFIED", self.evaluate()["reasons"])

    def test_same_day_future_and_weekend_bars_are_not_previous_closes(self):
        for day in ("20261221", "20261222", "20261220", "malformed"):
            self.daily["items"][0]["date"] = day
            row = select(self.quote, self.facts, [self.daily], day, self.at)
            self.assertIn("PREVIOUS_CLOSE_UNVERIFIED", row["reasons"])

    def test_stale_reference_cannot_manufacture_a_gap(self):
        # Thursday would pass at +10%. Friday actually closed at today's price.
        self.daily["items"] = [dict(date="20261217", ohlc=[10]*4),
                               dict(date="20261218", ohlc=[11]*4)]
        for items in (self.daily["items"], self.daily["items"][::-1]):
            row = select(self.quote, self.facts, [dict(self.daily, items=items)], "20261217", self.at)
            self.assertIn("PREVIOUS_CLOSE_UNVERIFIED", row["reasons"])
            self.assertIsNone(row["gain_pct"])
        self.assertEqual(self.evaluate()["gain_pct"], 0)

    def test_daily_history_ignores_current_bar_but_rejects_future_or_ambiguous_dates(self):
        self.daily["items"].append(dict(date="20261221", ohlc=[11]*4))
        self.assertEqual(self.evaluate()["state"], "SELECTED")
        for day in ("20261222", "20260230", "2026-12-18", 20261218, None):
            self.daily["items"][-1]["date"] = day
            self.assertIn("PREVIOUS_CLOSE_UNVERIFIED", self.evaluate()["reasons"])

    def test_timed_daily_history_requires_each_callback_in_request_window(self):
        self.daily["requested_utc"] = self.at.replace(minute=29).isoformat()
        bar = self.daily["items"][0]
        self.assertIn("PREVIOUS_CLOSE_UNVERIFIED", self.evaluate()["reasons"])
        bar["received_utc"] = self.at.isoformat()
        self.assertEqual(self.evaluate()["state"], "SELECTED")
        other = dict(date="20261217", ohlc=[9]*4)
        self.daily["items"].append(other)
        for clock in (None, "bad", self.at.replace(minute=28).isoformat(),
                      self.at.replace(second=1).isoformat()):
            other["received_utc"] = clock
            self.assertIn("PREVIOUS_CLOSE_UNVERIFIED", self.evaluate()["reasons"])
        other["received_utc"] = self.daily["requested_utc"]
        self.assertEqual(self.evaluate()["state"], "SELECTED")

    def test_prior_close_cannot_arrive_before_its_trading_date(self):
        self.daily["items"][0]["received_utc"] = "2026-12-18T01:00:00+00:00"
        self.assertIn("PREVIOUS_CLOSE_UNVERIFIED", self.evaluate()["reasons"])
        self.daily["items"][0].pop("received_utc")
        self.daily["ended_utc"] = "2026-12-18T01:00:00+00:00"
        self.assertIn("PREVIOUS_CLOSE_UNVERIFIED", self.evaluate()["reasons"])

    def reconnect(self):
        start = self.at.replace(minute=29).isoformat()
        self.quote.update(connection_epoch=2, connection_start_utc=start,
                          requested_utc=start, last_received_utc=self.at.isoformat())
        self.daily.update(connection_epoch=2, requested_utc=start)
        self.daily["items"][0]["received_utc"] = self.at.isoformat()
        self.facts["connection_epoch"] = 2

    def test_reused_daily_request_id_selects_only_current_connection(self):
        self.reconnect()
        old = dict(self.daily, connection_epoch=1, items=[])
        result = select(self.quote, self.facts, [old, self.daily], "20261218", self.at)
        self.assertEqual(result["state"], "SELECTED")
        for epoch in (1, None, 2.0, True):
            self.daily["connection_epoch"] = epoch
            self.assertIn("PREVIOUS_CLOSE_UNVERIFIED", self.evaluate()["reasons"])

    def test_reconnect_requires_current_facts_and_fresh_receipt_clocks(self):
        self.reconnect()
        old = self.at.replace(minute=28).isoformat()
        for record, field, value in ((self.facts, "connection_epoch", 1),
                                     (self.facts, "connection_epoch", 2.0),
                                     (self.quote, "last_received_utc", old),
                                     (self.quote, "requested_utc", old),
                                     (self.quote, "connection_start_utc", None),
                                     (self.daily, "requested_utc", old)):
            with self.subTest(field=field, value=value):
                previous = record[field]
                record[field] = value
                self.assertEqual(self.evaluate()["state"], "SELECTION_EVIDENCE_MISSING")
                record[field] = previous

    def test_legacy_evidence_epoch_does_not_enable_scoped_daily_history(self):
        self.facts["connection_epoch"] = 1
        self.assertEqual(self.evaluate()["state"], "SELECTED")
        self.daily["connection_epoch"] = 1
        self.assertIn("PREVIOUS_CLOSE_UNVERIFIED", self.evaluate()["reasons"])

    def test_new_trade_time_does_not_refresh_cached_last_price(self):
        from datetime import timedelta
        self.quote["last_trade_epoch"] = str(int(self.at.timestamp()))
        for age, selected in ((2, True), (2.001, False), (-0.01, False)):
            with self.subTest(age=age):
                self.quote["last_received_utc"] = (self.at-timedelta(seconds=age)).isoformat()
                decision = self.evaluate()
                self.assertEqual(decision["state"] == "SELECTED", selected)
                self.assertEqual("LAST_PRICE_NOT_FRESH" in decision["reasons"], not selected)

    def timed_volume(self):
        from datetime import timedelta
        self.quote.update(raw_volume="1000000.000", raw_volume_received_utc=self.at.isoformat(),
                          last_trade_epoch=str(int(self.at.timestamp()) - 1),
                          last_trade_epoch_received_utc=self.at.isoformat(),
                          requested_utc=(self.at - timedelta(seconds=10)).isoformat())
        self.facts["total_shares"] = 4000000

    def test_calibrated_volume_must_match_the_actual_sample(self):
        self.timed_volume()
        self.assertEqual(self.evaluate()["state"], "SELECTED")
        for raw in ("999999", "1000000.00001", "NaN", "1e6", True, None):
            with self.subTest(raw=raw):
                self.quote["raw_volume"] = raw
                row = self.evaluate()
                self.assertEqual(row["state"], "SELECTION_EVIDENCE_MISSING")
                for field in ("volume", "rvol"):
                    self.assertEqual(row["pillars"][field]["status"], "UNKNOWN")

    def test_new_trade_cannot_reuse_an_old_volume_receipt(self):
        from datetime import timedelta
        self.timed_volume()
        market = self.at - timedelta(seconds=1)
        self.quote["raw_volume_received_utc"] = market.isoformat()
        self.assertEqual(self.evaluate()["state"], "SELECTED")
        for field, invalid in (("raw_volume_received_utc", (market-timedelta(milliseconds=1)).isoformat()),
                               ("raw_volume_received_utc", None),
                               ("last_trade_epoch_received_utc", self.quote["requested_utc"]),
                               ("requested_utc", self.at.isoformat()),
                               ("last_trade_epoch", str(int(self.at.timestamp())-3)),
                               ("last_trade_epoch", "1.0")):
            with self.subTest(field=field):
                old = self.quote[field]
                self.quote[field] = invalid
                row = self.evaluate()
                self.assertIn("VOLUME_UNVERIFIED", row["reasons"])
                self.assertIn("RVOL_UNVERIFIED", row["reasons"])
                self.quote[field] = old

    def test_v5_rvol_requires_exact_twenty_completed_receipts(self):
        from datetime import timedelta
        self.timed_volume()
        days = [self.at.date()-timedelta(days=i) for i in range(1, 36)]
        dates = [d.strftime("%Y%m%d") for d in days if d.weekday() < 5 and d.strftime("%Y%m%d") != "20261126"][:20]
        bars = [dict(date=d, volume="200000.0", ohlc=[10]*4) for d in dates]
        self.daily.update(items=bars[::-1] + [dict(date="20261221", volume="7000000")],
                          duration="35 D", bar_size="1 day", use_rth=1, what="TRADES", format_date=1)
        self.facts.update(selected_dates=dates, raw_total="4000000.00")
        self.assertEqual(self.evaluate()["state"], "SELECTED")
        for field, value in (("selected_dates", dates[:-1]), ("selected_dates", dates[::-1]),
                             ("selected_dates", dates[:-1]+[dates[0]]), ("raw_total", "3999999"),
                             ("total_shares", None)):
            with self.subTest(field=field):
                original = self.facts[field]
                self.facts[field] = value
                self.assertIn("RVOL_UNVERIFIED", self.evaluate()["reasons"])
                self.facts[field] = original
        for replacement in ("199999", "199999.5", "NaN", True, None):
            with self.subTest(replacement=replacement):
                bars[3]["volume"] = replacement
                row = self.evaluate()
                self.assertIn("RVOL_UNVERIFIED", row["reasons"])
                self.assertEqual(row["pillars"]["volume"]["status"], "PASS")
        bars[3]["volume"] = 200000
        self.daily["items"].append(bars[3])
        self.assertIn("RVOL_UNVERIFIED", self.evaluate()["reasons"])
        self.daily["items"].pop()
        self.daily["use_rth"] = 0
        self.assertIn("RVOL_UNVERIFIED", self.evaluate()["reasons"])

    def test_float_requires_distinct_supported_sources_when_reported(self):
        for sources in (None, ["FINVIZ"], ["FINVIZ", "FINVIZ"], ["FINVIZ", {}]):
            self.facts["float_sources"] = sources
            self.assertIn("FLOAT_UNVERIFIED", self.evaluate()["reasons"])
        self.facts["float_sources"] = ["STOCKANALYSIS", "FINVIZ"]
        self.assertEqual(self.evaluate()["state"], "SELECTED")
        self.facts["float_shares"] = 250.5
        self.assertIn("FLOAT_UNVERIFIED", self.evaluate()["reasons"])

    def test_issuer_headlines_are_review_only_and_must_match_receipts(self):
        from hashlib import sha256
        stamp = self.at.isoformat()
        common = dict(symbol="XYZ", con_id=42, state="COMPLETE", requested_utc=stamp, ended_utc=stamp)
        issuer = dict(common, request_id=8, kind="issuer", items=[dict(name="XYZ.AI Inc", received_utc=stamp)])
        title = "XYZ.ai announces agreement"
        article = dict(headline=title, headline_sha256=sha256(title.encode()).hexdigest(), provider="DJ",
                       article_sha256="a"*64, received_utc=stamp, published_raw="2026-12-21 13:35:00")
        news = dict(common, request_id=9, kind="news", items=[article, article])
        self.facts["receipt_ids"].update(issuer=8, news=9)
        catalyst = self.facts["catalyst"] = dict(status="UNKNOWN", issuer="XYZ.AI Inc", article_ids=[])

        def pillar():
            return select(self.quote, self.facts, [self.daily, issuer, news], "20261218", self.at)["pillars"]["catalyst"]

        self.assertEqual(pillar()["issuer_headline_ids_for_review"], ["a"*64])
        self.assertEqual(pillar()["status"], "UNKNOWN")
        catalyst.update(status="ISSUER_EVENT", article_ids=["a"*64])
        self.assertEqual(pillar()["status"], "PASS")
        for row, key, bad in ((news, "con_id", 41), (issuer, "ended_utc", self.at.replace(second=1).isoformat()),
                              (article, "headline", "altered"), (catalyst, "article_ids", ["b"*64]),
                              (catalyst, "article_ids", []), (catalyst, "article_ids", ["a"*64]*2)):
            old = row[key]
            row[key] = bad
            self.assertEqual(pillar()["status"], "UNKNOWN")
            row[key] = old
        halt = "XYZ.ai Inc (XYZ) Halted due to corporate action"
        news["items"] = [dict(article, headline=halt, headline_sha256=sha256(halt.encode()).hexdigest())]
        self.assertEqual(pillar()["status"], "UNKNOWN")
        news["items"] = [article, dict(article, provider="OTHER")]
        self.assertEqual(pillar()["status"], "UNKNOWN")
        news["items"] = [article]
        catalyst["canonical_revalidation_required"] = True
        for raw, expected in (("2026-12-21 13:35:00", "UNKNOWN"),  # future in New York
                              ("20261221 09:30:00", "PASS"),
                              ("2026-12-20 14:30:00Z", "PASS"),
                              ("2026-12-20 14:29:59Z", "UNKNOWN"),
                              ("2026-12-21 09:30:01-05:00", "UNKNOWN"),
                              ("2026-12-21 09:30:00-05:00", "PASS"),
                              (None, "UNKNOWN")):
            with self.subTest(raw=raw):
                article["published_raw"] = raw
                self.assertEqual(pillar()["status"], expected)

    def test_v5_calibrated_feed_cannot_downgrade_to_legacy(self):
        self.timed_volume()
        self.facts.update(calibration_id="f"*64)
        self.quote.update(market_data_type=1, market_data_type_received_utc=self.at.isoformat())
        self.assertEqual(self.evaluate()["pillars"]["volume"]["status"], "PASS")
        for key in ("raw_volume", "raw_volume_received_utc", "market_data_type_received_utc"):
            original = self.quote.pop(key)
            self.assertIn("VOLUME_UNVERIFIED", self.evaluate()["reasons"])
            self.quote[key] = original
        for feed in (True, 1.0, 3, None):
            self.quote["market_data_type"] = feed
            self.assertIn("VOLUME_UNVERIFIED", self.evaluate()["reasons"])
        self.quote["market_data_type"] = 1
        self.facts["calibration_id"] = "invalid"
        self.assertIn("VOLUME_UNVERIFIED", self.evaluate()["reasons"])

    def test_orphaned_dates_cannot_verify_ratio_only(self):
        self.facts["selected_dates"] = ["20261218"]
        self.assertIn("RVOL_UNVERIFIED", self.evaluate()["reasons"])

    def test_detailed_issuer_claim_rechecks_all_bound_headlines(self):
        from hashlib import sha256
        stamp = self.at.isoformat()
        common = dict(symbol="XYZ", con_id=42, state="COMPLETE", requested_utc=stamp, ended_utc=stamp)
        issuer = dict(common, request_id=8, kind="issuer", items=[dict(name="XYZ.AI Inc", received_utc=stamp)])
        news = dict(common, request_id=9, kind="news", items=[])
        self.facts["receipt_ids"].update(issuer=8, news=9)
        self.facts["catalyst"] = dict(status="ISSUER_EVENT", issuer="XYZ.AI Inc", article_ids=["a"*64],
                                     canonical_revalidation_required=True)

        def article(title, letter="a"):
            return dict(headline=title, headline_sha256=sha256(title.encode()).hexdigest(), provider="DJ",
                        article_sha256=letter*64, received_utc=stamp, published_raw=stamp)

        def status(*items):
            news["items"] = list(items)
            row = select(self.quote, self.facts, [self.daily, issuer, news], "20261218", self.at)
            return row["pillars"]["catalyst"]["status"]

        positive = article("XYZ.AI wins contract")
        self.assertEqual(status(positive), "PASS")
        self.assertEqual(status(positive, article("Unrelated announces offering", "b")), "PASS")
        for title in ("XYZ.AI stock quote", "XYZ.AI seeks FDA approval", "XYZ.AI denies FDA approval",
                      "XYZ.AI announces termination of agreement", "XYZ.AI reports negative results"):
            with self.subTest(title=title):
                self.assertEqual(status(article(title)), "UNKNOWN")
        for title in ("XYZ.AI announces pricing of $20M private placement",
                      "XYZ.AI announces private-placement agreement", "XYZ.AI announces public offering", "XYZ.AI announces at-the-market agreement",
                      "XYZ.AI reports reverse split", "XYZ.AI announces warrant agreement"):
            with self.subTest(title=title):
                veto = article(title, "b")
                self.assertEqual(status(positive, veto), "FAIL")
                self.assertEqual(status(veto, positive), "FAIL")
                self.assertEqual(status(positive, dict(veto, headline_sha256="x")), "PASS")

    def test_detailed_cached_last_requires_current_request_and_trade(self):
        from datetime import timedelta
        self.timed_volume()
        self.facts.update(calibration_id="f"*64)
        self.quote.update(market_data_type=1, market_data_type_received_utc=self.at.isoformat(),
                          requested_utc=(self.at-timedelta(seconds=.5)).isoformat())
        for age in (0, .5):
            self.quote["last_received_utc"] = (self.at-timedelta(seconds=age)).isoformat()
            self.assertEqual(self.evaluate()["pillars"]["price"]["status"], "PASS")
        self.quote["last_received_utc"] = (self.at-timedelta(seconds=.51)).isoformat()
        self.assertEqual(self.evaluate()["pillars"]["price"]["status"], "UNKNOWN")
        self.quote["requested_utc"] = (self.at-timedelta(seconds=10)).isoformat()
        self.quote["last_received_utc"] = (self.at-timedelta(seconds=1.01)).isoformat()
        self.assertEqual(self.evaluate()["pillars"]["price"]["status"], "UNKNOWN")
        self.quote.pop("last_received_utc")
        row = self.evaluate()
        self.assertEqual(row["pillars"]["price"]["status"], "UNKNOWN")
        self.assertEqual(row["pillars"]["gain_pct"]["status"], "UNKNOWN")
        self.assertEqual(row["pillars"]["volume"]["status"], "PASS")
