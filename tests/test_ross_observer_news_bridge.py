from datetime import datetime, timezone
import json
import subprocess
import sys
import unittest
from unittest.mock import patch

from src.news.batch_rss_adapter import BatchRssNewsIntelligenceProvider
from src.news.evidence_store import CanonicalNewsEvidenceStore
from src.news.news_intelligence_contract import NewsBatchResult, NewsEvidence, RetrievalDiagnostics
from src.strategies.ross_momentum.observer_news_bridge import collect


class NewsBridgeTests(unittest.TestCase):
    candidate = {"symbol": "XYZ", "con_id": 3, "issuer": "XYZ Therapeutics", "rank": 1}

    def test_cli_offline_broker_titles_are_review_only(self):
        candidate = dict(self.candidate, ibkr_headlines=[{
            "headline": "XYZ Therapeutics Announces Public Offering", "article_sha256": "abc"}])
        output = subprocess.run(
            [sys.executable, "-m", "src.strategies.ross_momentum.observer_news_bridge", "--offline"],
            input=json.dumps([candidate]), text=True, capture_output=True, timeout=15, check=True)
        row, = json.loads(output.stdout)
        self.assertEqual(row["state"], "OFFLINE")
        self.assertEqual(row["batch"]["sources_attempted"], 0)
        event, = row["ibkr_events"]
        self.assertTrue(event["dilution_or_offering"])
        self.assertFalse(event["qualified"])
        self.assertEqual(event["article_sha256"], "abc")
        self.assertFalse(row["execution_allowed"])

    def test_private_placement_without_offering_keyword(self):
        titles = ["XYZ Therapeutics announces pricing of $20M private placement",
                  "XYZ Therapeutics private-placement agreement", "XYZ Therapeutics opens private clinic"]
        row, = collect([dict(self.candidate, ibkr_headlines=[{"headline": t} for t in titles])],
                       network_allowed=False)
        self.assertEqual([e["dilution_or_offering"] for e in row["ibkr_events"]], [True, True, False])
        self.assertFalse(any(e["qualified"] for e in row["ibkr_events"]))

    def test_ambiguous_binding_rejected_before_fetch(self):
        with self.assertRaises(ValueError):
            collect([self.candidate, dict(self.candidate, symbol="ZZZ")], network_allowed=False)

    def test_canonical_service_with_fixture_provider(self):
        now = datetime.now(timezone.utc)
        item = NewsEvidence(
            symbol="XYZ", company_name="XYZ Therapeutics", evidence_id="fixture",
            headline="XYZ Therapeutics Announces Public Offering", source_tier="fast",
            published_at=now, fetched_at=now, first_seen_at=now,
            original_source="PR Newswire", source_domain="prnewswire.com")

        def fixture(batch, request, policy):
            self.assertTrue(policy.network_allowed)
            self.assertFalse(policy.allow_cache_read or policy.allow_cache_write)
            self.assertEqual(policy.metadata["query_limit"], 4)
            return NewsBatchResult(
                candidates=batch, evidence_by_symbol={"XYZ": (item,)},
                diagnostics=RetrievalDiagnostics(retrieval_status="success", provider_available=True))

        with patch.object(BatchRssNewsIntelligenceProvider, "get_news", side_effect=fixture), \
                patch.object(CanonicalNewsEvidenceStore, "read", side_effect=AssertionError), \
                patch.object(CanonicalNewsEvidenceStore, "write", side_effect=AssertionError):
            row, = collect([self.candidate])
        json.dumps(row, allow_nan=False)
        article, = row["headlines"]
        self.assertEqual(article["headline"], item.headline)
        self.assertEqual(article["published_at"], now.isoformat())
        self.assertFalse(article["assessment"]["qualified"])
        self.assertFalse(row["execution_allowed"])
