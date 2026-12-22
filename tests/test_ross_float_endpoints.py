"""Offline regressions for the Ross public float providers and their timing receipts."""
from unittest import TestCase
from unittest.mock import Mock, patch

from src.strategies.ross_momentum import observer_float_bridge as bridge
from src.strategies.ross_momentum.observation_float import provider_pair_state


class FloatEndpointTests(TestCase):
    def setUp(self):
        self.fin = dict(symbol="PMAX", con_id=11, provider="FINVIZ", display="0.29M",
                        shares=290000, url="https://finviz.com/stock?t=PMAX", page_sha256="a"*64)
        self.stock = dict(symbol="PMAX", con_id=11, provider="STOCKANALYSIS", display="290,834",
                          shares=290834, url="https://stockanalysis.com/stocks/pmax/statistics/",
                          page_sha256="b"*64)

    def test_both_routes_keep_precision_guard(self):
        for route in ("stock", "quote.ashx"):
            fin = dict(self.fin, url=f"https://finviz.com/{route}?t=PMAX")
            self.assertEqual(provider_pair_state(fin, self.stock, "PMAX", 11), "PRECISION_UNCERTAIN")
            precise = dict(fin, display="290,000")
            self.assertEqual(provider_pair_state(precise, self.stock, "PMAX", 11), "AGREE_REVIEW_ONLY")

    def test_reject_alternate_identities(self):
        for url in ("https://finviz.com/stock?t=ABC", "https://finviz.com/stock?t=PMAX&t=ABC",
                    "https://finviz.com.example/stock?t=PMAX", "http://finviz.com/stock?t=PMAX"):
            self.assertEqual(provider_pair_state(dict(self.fin, url=url), self.stock, "PMAX", 11), "UNAVAILABLE")

    def test_extra_redirect_never_followed(self):
        from src.market_data.float_provider import FloatProvider
        http = Mock()
        http.get.return_value.status_code = 301
        with patch("src.market_data.float_provider._optional_provider_module", side_effect=[http, Mock()]):
            self.assertEqual(FloatProvider.provider_finviz(None, "PMAX"), (None, "HTTP_ERROR"))
        self.assertEqual(http.get.call_args.args, ("https://finviz.com/stock?t=PMAX",))
        self.assertFalse(http.get.call_args.kwargs["allow_redirects"])
        http.get.assert_called_once()

    def test_success_and_failure_both_record_elapsed_time(self):
        p = Mock()
        p.provider_yahoo.side_effect = [(1000000, "OK"), TimeoutError()]
        with patch.object(bridge, "monotonic_ns", side_effect=[0, 5_000_000, 6_000_000, 66_000_000]):
            self.assertEqual(bridge._fetch(p, "YAHOO", "PMAX")["provider_elapsed_ms"], 5)
            failed = bridge._fetch(p, "YAHOO", "PMAX")
            self.assertEqual((failed["status"], failed["provider_elapsed_ms"]), ("TimeoutError", 60))

    def test_no_new_measurement_on_cache_hit(self):
        receipt = dict(cached=True, provider="YAHOO", provider_elapsed_ms=300, shares=290000)
        p = Mock()
        with patch("src.strategies.ross_momentum.observer_float_cache.lookup", return_value=receipt):
            r = bridge._review("PMAX", 11, [self.fin], p, persistent=True)
        self.assertNotIn("provider_elapsed_ms", r["observations"][0])
        self.assertEqual(receipt["provider_elapsed_ms"], 300)
        p.provider_yahoo.assert_not_called()
