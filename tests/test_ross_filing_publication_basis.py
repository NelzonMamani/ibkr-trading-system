"""Synthetic filing headlines must not promote malformed publication evidence."""
from types import SimpleNamespace
import time

import pytest

from src.news.news_fetcher import Headline
from src.strategies.ross_momentum.policy.catalyst_policy import assess_issuer_event


def assess(provenance, **extras):
    item = Headline("EXAI reports earnings in Form 8-K", "publisher", time.time() - 60,
                    "https://example.invalid/filing", timestamp_provenance=provenance)
    return assess_issuer_event("EXAI", SimpleNamespace(**vars(item), **extras))


@pytest.mark.parametrize("basis", [None, "", False, "UPDATED", "updated ", ["updated"], {"published": True}])
@pytest.mark.parametrize("direct", [True, False])
def test_explicit_malformed_basis_does_not_inherit_legacy_qualification(basis, direct):
    facts = {"selected_time_basis": basis}
    result = assess(facts) if direct else assess({}, raw={"timestamp_provenance": facts})
    assert not result["qualified"]
    assert result["reason"] == "publication_provenance_unverified"


def test_direct_claim_cannot_hide_update_only_raw_evidence():
    result = assess({"selected_time_basis": "published"},
                    raw={"timestamp_provenance": {"selected_time_basis": "updated"}})
    assert not result["qualified"]
    assert result["reason"] == "publication_time_unverified_update_only"


def test_existing_legacy_and_published_controls_and_update_denial():
    assert assess({})["qualified"]
    assert assess({"selected_time_basis": "published"})["qualified"]
    result = assess({"selected_time_basis": "updated"})
    assert not result["qualified"]
    assert result["reason"] == "publication_time_unverified_update_only"
