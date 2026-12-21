"""Public float checks use synthetic pages only."""
from threading import Lock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from src.strategies.ross_momentum.observation_float import capture, comparison


def row(provider, shares, seconds):
    return dict(provider=provider, symbol="XYZ", con_id=42, shares=shares, page_sha256="f"*64,
                requested_utc=f"2026-12-21T14:00:{seconds:02}+00:00",
                received_utc=f"2026-12-21T14:00:{seconds+1:02}+00:00")


class FloatStudyTest(TestCase):
    def setUp(self):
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
            result = comparison(self.primary, "XYZ", 42, Mock(return_value=[dict(self.yahoo, **changes)]))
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
