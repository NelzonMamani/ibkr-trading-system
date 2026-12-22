"""Public float checks use synthetic pages only."""
from threading import Lock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from src.strategies.ross_momentum.observation_float import capture, comparison


def row(provider, shares, seconds):
    urls = {"FINVIZ": "https://finviz.com/quote.ashx?t=XYZ",
            "STOCKANALYSIS": "https://stockanalysis.com/stocks/xyz/statistics/",
            "YAHOO": "https://finance.yahoo.com/quote/XYZ/key-statistics/"}
    return dict(provider=provider, symbol="XYZ", con_id=42, shares=shares, display=f"{shares:,}",
                url=urls[provider], page_sha256={"FINVIZ":"a", "STOCKANALYSIS":"b", "YAHOO":"c"}[provider]*64,
                requested_utc=f"2026-12-21T14:00:{seconds:02}+00:00",
                received_utc=f"2026-12-21T14:00:{seconds+1:02}+00:00")


class FloatStudyTest(TestCase):
    def setUp(self):
        env = patch.dict("os.environ", {"ROSS_FMP_API_KEY": ""})
        env.start()
        self.addCleanup(env.stop)
        self.primary = [dict(provider="FINVIZ", issue="HTTPError"), row("STOCKANALYSIS", 20_000_000, 1)]
        self.yahoo = row("YAHOO", 19_800_000, 3)

    def test_independent_fallback_does_not_change_original_receipts(self):
        api = SimpleNamespace(lock=Lock(), float_results=[], float_comparisons=[])
        fetch = Mock(side_effect=[self.primary, [self.yahoo]])
        capture(api, api.float_results, "XYZ", 42, fetch)
        self.assertEqual(api.float_results, self.primary)
        fetch.assert_called_with("XYZ", 42, yahoo_only=True)
        study, = api.float_comparisons
        self.assertEqual(study["state"], "AGREE_REVIEW_ONLY")
        self.assertFalse(study["execution_allowed"])
        self.assertEqual(study["available_utc"], self.yahoo["received_utc"])

    def test_do_not_override_existing_agreement_conflict_or_double_failure(self):
        fetch = Mock()
        for second in (row("FINVIZ", 1_000_000, 1), row("FINVIZ", 20_000_000, 1)):
            self.assertIsNone(comparison([second, self.primary[1]], "XYZ", 42, fetch))
        self.assertIsNone(comparison([self.primary[0], dict(provider="STOCKANALYSIS", issue="HTTPError")],
                                     "XYZ", 42, fetch))
        fetch.assert_not_called()

    def test_threshold_and_identity(self):
        for changes in (dict(shares=20_000_001), dict(shares=19_000_000)):
            result = comparison(self.primary, "XYZ", 42, Mock(return_value=[dict(self.yahoo, display=str(changes["shares"]), **changes)]))
            self.assertEqual(result["state"], "CONFLICT")
        for changes in (dict(symbol="ZZZ"), dict(con_id=41), dict(page_sha256=""), dict(shares=True),
                        dict(received_utc="2026-12-21T14:00:49+00:00"), dict(provider="FINVIZ"),
                        dict(received_utc=self.primary[1]["requested_utc"]), dict(issue="HTTPError")):
            result = comparison(self.primary, "XYZ", 42, Mock(return_value=[dict(self.yahoo, **changes)]))
            self.assertEqual(result["state"], "UNAVAILABLE")

    def test_rotation_drops_late_results(self):
        api = SimpleNamespace(lock=Lock(), float_results=[], float_comparisons=[])
        old = api.float_results

        def fetch(*args, **kwargs):
            if kwargs:
                api.float_results = []
                return [self.yahoo]
            return self.primary

        capture(api, old, "XYZ", 42, fetch)
        self.assertEqual(old, self.primary)
        self.assertFalse(api.float_results)
        self.assertFalse(api.float_comparisons)

    def test_independent_pages_match_their_provider_and_display(self):
        for changes in (dict(display="198.0M"), dict(display="19,80,0000"), dict(display="19.8000001M"),
                        dict(url=self.primary[1]["url"]), dict(page_sha256=self.primary[1]["page_sha256"])):
            with self.subTest(changes=changes):
                result = comparison(self.primary, "XYZ", 42, Mock(return_value=[dict(self.yahoo, **changes)]))
                self.assertEqual(result["state"], "UNAVAILABLE")
        bad = [self.primary[0], dict(self.primary[1], display="2.00M")]
        fetch = Mock()
        self.assertIsNone(comparison(bad, "XYZ", 42, fetch))
        fetch.assert_not_called()

    def test_display_precision_can_hide_a_threshold_crossing(self):
        for left, first, right, second, expected in (
                (20_000_000, "20.00M", 19_800_000, "19.80M", "PRECISION_UNCERTAIN"),
                (10_000_000, "10.00M", 10_200_000, "10.20M", "PRECISION_UNCERTAIN"),
                (6_040_000, "6.04M", 6_050_000, "6.05 M", "AGREE_REVIEW_ONLY"),
                (433_686, "433,686", 433_700, "433.70K", "AGREE_REVIEW_ONLY"),
                (1_410_000, "1.41M", 1_480_000, "1.48M", "CONFLICT")):
            with self.subTest(first=first, second=second):
                primary = [self.primary[0], dict(self.primary[1], shares=left, display=first)]
                alternate = dict(self.yahoo, shares=right, display=second)
                result = comparison(primary, "XYZ", 42, Mock(return_value=[alternate]))
                self.assertEqual(result["state"], expected)
                self.assertFalse(result["execution_allowed"])

    def test_archived_primary_pair_needs_distinct_valid_receipts(self):
        from src.strategies.ross_momentum.observation_float import provider_pair_state
        first = dict(row("FINVIZ", 6_040_000, 1), display="6.04M")
        second = dict(row("STOCKANALYSIS", 6_060_000, 2), display="6.06M")
        self.assertEqual(provider_pair_state(first, second, "XYZ", 42), "AGREE_REVIEW_ONLY")
        for invalid in (first, dict(second, display="6.04M"), dict(second, page_sha256=first["page_sha256"]),
                        dict(second, con_id=43), dict(second, url=first["url"]), None):
            self.assertEqual(provider_pair_state(first, invalid, "XYZ", 42), "UNAVAILABLE")

    def test_missing_primary_receipt_only_produces_review_evidence(self):
        for provider, missing in (("FINVIZ", "STOCKANALYSIS"), ("STOCKANALYSIS", "FINVIZ")):
            api = SimpleNamespace(lock=Lock(), float_results=[], float_comparisons=[])
            primary = [row(provider, 19_800_000, 1)]
            fetch = Mock(side_effect=[primary, [self.yahoo]])
            capture(api, api.float_results, "XYZ", 42, fetch)
            self.assertEqual(api.float_results, primary)
            review, = api.float_comparisons
            self.assertEqual(review["state"], "AGREE_REVIEW_ONLY")
            self.assertEqual(review["missing_provider"], missing)
            self.assertEqual(review["primary_status"], "NO_RECEIPT")
            self.assertFalse(review["execution_allowed"])
            self.assertEqual(fetch.call_count, 2)

    def test_no_fallback_for_ambiguous_primary_identity(self):
        fetch = Mock()
        for other in (None, dict(provider=[]), dict(self.primary[0], con_id=77),
                      dict(self.primary[0], symbol="ABC"), self.primary[1]):
            self.assertIsNone(comparison([other, self.primary[1]], "XYZ", 42, fetch))
        fetch.assert_not_called()

    def test_fallback_transport_failure_preserves_primary_data(self):
        for response in (TimeoutError("private detail"), None, [], [None]):
            api = SimpleNamespace(lock=Lock(), float_results=[], float_comparisons=[])
            capture(api, api.float_results, "XYZ", 42, Mock(side_effect=[self.primary, response]))
            self.assertEqual(api.float_results, self.primary)
            review, = api.float_comparisons
            self.assertEqual(review["state"], "UNAVAILABLE")
            self.assertFalse(review["execution_allowed"])
            self.assertNotIn("private detail", str(review))
            self.assertNotIn("available_utc", review)

    def test_expired_queue_item_skips_network(self):
        api = SimpleNamespace(lock=Lock(), float_results=[], float_comparisons=[])
        fetch = Mock()
        capture(api, [], "XYZ", 42, fetch)
        fetch.assert_not_called()

    def test_failed_primary_batch_does_not_poison_next_contract(self):
        for response in (TimeoutError("private detail"), None, [], [None]):
            api = SimpleNamespace(lock=Lock(), float_results=[], float_comparisons=[])
            fetch = Mock(side_effect=[response, self.primary, [self.yahoo]])
            capture(api, api.float_results, "ABC", 43, fetch)
            self.assertFalse(api.float_results)
            failure, = api.float_comparisons
            self.assertEqual(failure["state"], "UNAVAILABLE")
            self.assertFalse(failure["execution_allowed"])
            self.assertNotIn("private detail", str(failure))
            capture(api, api.float_results, "XYZ", 42, fetch)
            self.assertEqual(api.float_results, self.primary)
            self.assertEqual(api.float_comparisons[-1]["state"], "AGREE_REVIEW_ONLY")

    def fmp_capture(self, change=None, status=200, yahoo=None, enabled=True):
        from datetime import datetime, timezone, timedelta
        from zoneinfo import ZoneInfo
        import json
        now = datetime.now(timezone.utc)
        today = now.astimezone(ZoneInfo("America/New_York")).date().isoformat()
        data = dict(symbol="XYZ", date=today+" 00:00:00", floatShares=19_800_000,
                    outstandingShares=30_000_000)
        data.update(change or {})
        primary = [self.primary[0], dict(self.primary[1], requested_utc=(now-timedelta(seconds=2)).isoformat(),
                                        received_utc=(now-timedelta(seconds=1)).isoformat())]
        api = SimpleNamespace(lock=Lock(), float_results=[], float_comparisons=[])
        with patch.dict("os.environ", {"ROSS_FMP_API_KEY": "test-key" if enabled else ""}), \
                patch("http.client.HTTPSConnection") as client:
            response = client.return_value.getresponse.return_value
            response.status = status
            response.getheader.return_value = "7200"
            response.read.return_value = json.dumps([data]).encode()
            capture(api, api.float_results, "XYZ", 42, Mock(side_effect=[primary, yahoo or []]))
            result, = api.float_comparisons
            self.assertFalse(result["execution_allowed"])
            self.assertEqual(api.float_results, primary)
            self.assertNotIn("test-key", str(result))
            return result, client

    def test_fmp_review_uses_header_and_only_float_shares(self):
        result, client = self.fmp_capture()
        self.assertEqual(result["state"], "AGREE_REVIEW_ONLY")
        self.assertEqual(result["alternative"]["shares"], 19_800_000)
        self.assertEqual(result["comparison_provider"], "FMP")
        request = client.return_value.request.call_args
        self.assertNotIn("test-key", request.args[1])
        self.assertEqual(request.kwargs["headers"]["apikey"], "test-key")
        client.return_value.close.assert_called_once()

    def test_fmp_rejects_stale_mismatched_or_unavailable_results(self):
        for change in (dict(date="2001-01-01"), dict(symbol="ABC"), dict(floatShares=None),
                       dict(floatShares=True), dict(floatShares=31_000_000)):
            self.assertEqual(self.fmp_capture(change)[0]["state"], "UNAVAILABLE")
        for status in (302, 401, 429, 503):
            result, client = self.fmp_capture(status=status)
            self.assertEqual(result["state"], "UNAVAILABLE")
            client.return_value.request.assert_called_once()
            self.assertEqual(result["alternative"]["retry_after_s"], 7200)
        self.assertEqual(self.fmp_capture(dict(floatShares=10_000_000))[0]["state"], "CONFLICT")
        self.fmp_capture(enabled=False)[1].assert_not_called()
