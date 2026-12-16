"""Offline stock selection. An issuer label does not bind the subsequent event."""
from dataclasses import replace

import pytest

from test_ross_operational_issuer_news import item, offline, ross
from src.news.news_intelligence_contract import NewsBatchResult, NewsCandidate, RetrievalDiagnostics


@pytest.mark.parametrize("title,positive", [
    ("Test Audio Inc. (TAUD) LTX350 to Market AI Capacity", False),
    ("TAUD launches review of LTX350 AI capacity", False),
    ("TAUD expands coverage of LTX350 AI products", False),
    ("TAUD launches its AI platform", True),
    ("Test Audio Inc SEC Filing (Dec 15, 2026)", False),
    ("TAUD Form 8-K", False),
    ("TAUD reports earnings beat", True),
])
def test_issuer_event_must_belong_to_named_issuer(title, positive):
    issuer = NewsCandidate("TAUD", company_name="Test Audio Inc.", exchange="NASDAQ")
    record = replace(item(title), symbol="TAUD", company_name=issuer.company_name, aliases=())
    result = NewsBatchResult(candidates=(issuer,), request=ross._ross_news_request(),
                             diagnostics=RetrievalDiagnostics(provider_available=True))
    context = ross._ross_news_context_from_evidence("TAUD", (record,), None, result)
    assert context["qualification_decisions"][0]["qualified"] is positive
    assert context["ross_catalyst_valid"] is positive
