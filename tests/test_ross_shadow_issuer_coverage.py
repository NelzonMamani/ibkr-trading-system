"""Use the scanner's real issuer attribution with offline evidence only."""
import pytest

from test_ross_operational_issuer_news import CANDIDATE, item, offline, ross
from src.news.news_intelligence_contract import NewsBatchResult, RetrievalDiagnostics
from src.strategies.ross_momentum.policy.contextual_selection import compare


def evidence(title="JPM reports earnings beat", age=60):
    result = NewsBatchResult(candidates=(CANDIDATE,), diagnostics=RetrievalDiagnostics(
        provider_available=False, provider_status="provider_unavailable"))
    return ross._ross_news_context_from_evidence("JPM", (item(title, age),), None, result)


ROW = dict(symbol="JPM", catalyst_status="CONFIRMED", data_quality_flags=["NEWS_DELAYED"])


def test_partial_retrieval_cannot_erase_a_qualified_current_event():
    news = evidence()
    assert news["acquisition_health"] == "degraded" and not news["news_available"]
    assert compare(ROW, news)["pillars"]["catalyst"] == dict(
        status="PASS", value="CONFIRMED", reason="VERIFIED_EVENT_PARTIAL_COVERAGE")


@pytest.mark.parametrize("patch", [
    {"qualifying_evidence_ids": ["different"]}, {"qualification_decisions": []},
    {"qualification_reason": "no_valid_canonical_event"}, {"catalyst_evidence": {}},
    {"ross_catalyst_valid": False}, {"news_diagnostic_status": "stale_news"},
    {"dilution_flag": True}, {"adverse": True},
])
def test_incomplete_or_conflicting_confirmation(patch):
    result = compare(ROW, dict(evidence(), **patch))
    assert result["pillars"]["catalyst"]["status"] == "UNAVAILABLE"
    if patch.get("dilution_flag") or patch.get("adverse"):
        assert result["decision"] == "BLOCKED"


def test_rejected_or_expired_item_cannot_establish_absence_or_presence():
    for news in (evidence(age=21601), evidence("JPM mentioned in market roundup")):
        assert compare(dict(ROW, catalyst_status="ABSENT"), news)["pillars"]["catalyst"]["status"] == "UNAVAILABLE"
    assert compare(dict(ROW, symbol="OTHER"), evidence())["pillars"]["catalyst"]["status"] == "UNAVAILABLE"
