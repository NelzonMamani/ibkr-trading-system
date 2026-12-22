"""P01 broker-to-RSS research linkage. No live data or broker dependencies."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from unittest import TestCase

from src.strategies.ross_momentum.observer_enrichment import _join_headlines
from src.strategies.ross_momentum.observer_news_bridge import _broker_links


class BrokerLinksTest(TestCase):
    at = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
    key = "a" * 64
    title = "XYZ wins contract"

    def article(self, **changes):
        record = dict(headline=self.title, article_sha256=self.key, provider="NEWS",
                      headline_sha256=sha256(self.title.encode()).hexdigest(),
                      published_raw=(self.at - timedelta(minutes=5)).isoformat(),
                      received_utc=(self.at - timedelta(seconds=30)).isoformat())
        return dict(record, **changes)

    def join(self, articles, *, include_review=True):
        candidate = dict(symbol="XYZ", con_id=42, ibkr_headlines=articles)
        result = dict(symbol="XYZ", con_id=42, received_utc=self.at.isoformat(),
                      headlines=[dict(headline=self.title)])
        if include_review:
            result["ibkr_link_review"] = _broker_links(articles, self.at)
        _join_headlines([candidate], [result])
        return result["headlines"][0]["matching_ibkr_ids"]

    def test_repeated_receipts_are_one_link(self):
        self.assertEqual(self.join([self.article(), self.article(received_utc=self.at.isoformat())]),
                         [self.key])

    def test_conflicting_id_cannot_hide_behind_an_intact_headline(self):
        for change in (dict(provider="OTHER"), dict(headline="XYZ loses contract"),
                       dict(headline_sha256="bad"), dict(published_raw="invalid")):
            articles = [self.article(), self.article(**change), self.article(article_sha256="b"*64)]
            for ordered in (articles, articles[::-1]):
                self.assertEqual(self.join(ordered), ["b"*64])
                self.assertEqual(_broker_links(ordered, self.at)["conflicting_ids"], [self.key])

    def test_stale_future_and_unbound_clocks(self):
        for change in (dict(published_raw=(self.at-timedelta(days=2)).isoformat()),
                       dict(received_utc=(self.at+timedelta(seconds=1)).isoformat()),
                       dict(published_raw=self.at.isoformat()), dict(published_raw=None),
                       dict(article_sha256="malformed"), dict(headline_sha256="wrong")):
            self.assertEqual(self.join([self.article(**change)]), [])
        self.assertEqual(self.join([self.article()], include_review=False), [])
