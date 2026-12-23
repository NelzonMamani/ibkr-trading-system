"""Ross P01 title routing for research only."""
from datetime import datetime, timezone
from hashlib import sha256
from unittest import TestCase

from src.strategies.ross_momentum.observer_news_bridge import broker_triage


class BrokerTriageTest(TestCase):
    at = datetime(2026, 12, 22, 15, tzinfo=timezone.utc)

    def item(self, title):
        return dict(article_sha256="a"*64, headline=title, headline_sha256=sha256(title.encode()).hexdigest(),
                    provider="DJ", published_raw="2026-12-22T14:20:00+00:00",
                    received_utc="2026-12-22T14:21:00+00:00")

    def test_route_is_not_qualification(self):
        for title, route in (
                ("{A:8:L:en}* Stock (XYZ) Paused due to volatility", "MARKET_STATUS"),
                ("Stock (XYZ) Resumed Trading", "MARKET_STATUS"),
                ("Stocks to Watch: A, B, C", "MARKET_COMMENTARY"),
                ("XYZ Price Target Raised after contract", "MARKET_COMMENTARY"),
                ("XYZ Ships Product -2-", "CONTINUATION_FRAGMENT"),
                ("XYZ Files 8K - Unregistered Equity Sales", "CAPITAL_STRUCTURE_REVIEW"),
                ("XYZ Announces Moratorium on New Equity Offerings", "CAPITAL_STRUCTURE_REVIEW"),
                ("XYZ Selected for Award of $3B contract", "CORPORATE_REVIEW"),
                ("XYZ Launches New Product", "CORPORATE_REVIEW"),
                ("XYZ Law Firm Investigates", "LEGAL_REVIEW"),
                ("Press release: XYZ", "UNRESOLVED")):
            with self.subTest(title=title):
                data = broker_triage([self.item(title)], self.at)
                self.assertEqual(data["triage_by_id"]["a"*64], dict(
                    route=route, evidence_state="LINK_ELIGIBLE", qualified=False, execution_allowed=False))

    def test_dedupe_conflict_and_damage(self):
        item = self.item("XYZ Files 8K")
        self.assertEqual(len(broker_triage([item, item], self.at)["triage_by_id"]), 1)
        conflicting = self.item("XYZ Price Target Cut")
        for batch in ([item, conflicting], [conflicting, item]):
            review = broker_triage(batch, self.at)
            self.assertEqual(review["eligible_ids"], [])
            self.assertEqual(review["triage_by_id"]["a"*64]["evidence_state"], "CONFLICT")
            self.assertEqual(review["triage_by_id"]["a"*64]["route"], "UNRESOLVED")
        damaged = dict(item, headline_sha256="invalid")
        review = broker_triage([damaged, None, {}, dict(item, article_sha256=[])], self.at)
        self.assertEqual(review["triage_by_id"]["a"*64]["evidence_state"], "INVALID_TITLE")
        self.assertEqual(review["distinct_ids"], len(review["triage_by_id"]))

    def test_stale_or_ambiguous_clock_keeps_only_descriptive_route(self):
        item = self.item("XYZ Files 8K")
        for stamp in ("2026-12-18T12:00:00Z", "2026-12-22 14:20:00", None):
            review = broker_triage([dict(item, published_raw=stamp)], self.at)
            self.assertEqual(review["eligible_ids"], [])
            self.assertEqual(review["triage_by_id"]["a"*64]["evidence_state"], "UNVERIFIED_OR_STALE")

    def test_replay_requires_complete_issuer_and_news_by_decision(self):
        from tools.ross.review_sessions import news_context
        epoch = int(self.at.timestamp() - 3600) * 10**9
        article = self.item("Example Company Announces Agreement")
        common = dict(symbol="XYZ", con_id=42, requested_utc="2026-12-22T14:20:00+00:00",
                      ended_utc="2026-12-22T14:22:00+00:00", state="COMPLETE")
        issuer = dict(common, kind="issuer", request_id=1,
                      items=[dict(name="Example Company", received_utc=article["received_utc"])])
        news = dict(common, kind="news", request_id=2, items=[article, article])
        row, = news_context([issuer, news], self.at, epoch)
        self.assertEqual((row["records"], row["distinct_ids"], row["fresh_ids"], row["issuer_matches"]),
                         (2, 1, 1, 1))
        self.assertFalse(row["qualified"] or row["execution_allowed"])
        for invalid in (dict(news, connection_epoch=epoch+1), dict(news, con_id=43),
                        dict(news, ended_utc="2026-12-22T15:01:00+00:00")):
            row, = news_context([issuer, invalid], self.at, epoch, ("XYZ", 42))
            self.assertEqual(row["fresh_ids"], 0)
