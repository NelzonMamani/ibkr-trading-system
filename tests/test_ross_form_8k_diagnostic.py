"""Generic Form 8-K references cannot establish an issuer event."""
import time

import pytest

from src.news.news_fetcher import Headline
from src.strategies.ross_momentum.policy.catalyst_policy import assess_issuer_event


def assess(title, *, age=60, **kwargs):
    item = Headline(title, "publisher", time.time() - age, "https://example.org/news",
                    company_name="Example AI Holdings Inc", **kwargs)
    return assess_issuer_event("EXAI", item)


@pytest.mark.parametrize("title", [
    "Form 8K Example AI Holdings Inc For: 14 December By Publisher",
    "EXAI: Example AI Holdings Inc filed SEC Form 8-K: Other Events, Financial Statements and Exhibits",
    "EXAI files Form 8-K",
])
def test_generic_filing_needs_an_underlying_issuer_event(title):
    result = assess(title)
    assert result["qualified"] is False
    assert result["reason"] == "form_8k_without_attributed_event"


@pytest.mark.parametrize("title,options,reason", [
    ("EXAI filed Form 8-K", {"age": 86400}, "missing_future_or_stale_publication_time"),
    ("EXAI filed Form 8-K", {"source_tier": "research"}, "research_only_evidence"),
    ("OTHER filed Form 8-K", {}, "issuer_match_unverified"),
    ("EXAI filed Form 8-K for public offering", {}, "dilution_or_offering"),
    ("EXAI filed Form 8-Kit", {}, "no_catalyst_classification"),
    ("EXAI reports earnings", {"timestamp_provenance": "bad"}, "publication_provenance_unverified"),
])
def test_filing_diagnostic_preserves_prior_rejections(title, options, reason):
    result = assess(title, **options)
    assert result["qualified"] is False
    assert result["reason"] == reason


def test_independently_attributed_earnings_stays_earnings():
    result = assess("EXAI reports earnings in Form 8-K")
    assert result["qualified"] is True
    assert result["catalyst_type"] == "EARNINGS"


@pytest.mark.parametrize("malformed", [False, 0, "", [], None])
def test_falsey_non_mapping_cannot_disappear_into_default_provenance(malformed):
    result = assess("EXAI reports earnings", timestamp_provenance=malformed)
    assert result["qualified"] is False
    assert result["reason"] == "publication_provenance_unverified"
