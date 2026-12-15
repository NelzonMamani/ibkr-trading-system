from dataclasses import replace
import json

import pytest

from src.strategies.statistical_intraday_momentum.signal_engine.features import (
    CompletedContextError, _context_fingerprint,
)
from test_completed_context import (
    END, build, bundle_for, chain, facts, owner, prohibit_acquisition_and_mutation, report,
)


@pytest.mark.parametrize("field", ["bid", "ask", "last", "volume"])
@pytest.mark.parametrize("receipt", ["unavailable", "missing"])
def test_required_quote_value_cannot_override_its_absence_receipt(facts, field, receipt):
    if receipt == "unavailable":
        quote = replace(facts.quote, field_availability={field: False})
    else:
        quote = replace(facts.quote, missing_fields_observed_at_utc={field: END.isoformat()})
    with pytest.raises(CompletedContextError, match="QUOTE_FIELD_AVAILABILITY_CONFLICT"):
        build(facts, quote=quote)


@pytest.mark.parametrize("availability", [{"ask": "false"}, {"ask": 1}, ["ask"], None])
def test_malformed_availability_does_not_confirm_a_required_field(facts, availability):
    with pytest.raises(CompletedContextError, match="QUOTE_FIELD_AVAILABILITY_CONFLICT"):
        build(facts, quote=replace(facts.quote, field_availability=availability))


@pytest.mark.parametrize("availability", [{}, {"ask": True, "close": False},
                         {"bid": True, "ask": True, "last": True, "volume": True}])
def test_legacy_and_consistent_quote_receipts_keep_completed_context(facts, availability):
    quote = replace(facts.quote, field_availability=availability)
    context = build(facts, quote=quote)
    assert context["last_price"] == quote.last
    assert context["day_volume"] == quote.volume


@pytest.mark.parametrize("contradictory", [False, True])
def test_offline_replay_preserves_legacy_receipts_and_rejects_explicit_absence(facts, contradictory):
    bundle = bundle_for(build(facts))
    row, = bundle["sessions"]
    quote = row["source_facts"]["quote"]
    del quote["missing_fields_observed_at_utc"]
    if contradictory:
        quote["field_availability"] = {"ask": False}
    else:
        del quote["field_availability"]
    row["expected_source_sha256"] = _context_fingerprint(row["source_facts"])
    if contradictory:
        with pytest.raises(CompletedContextError, match="QUOTE_FIELD_AVAILABILITY_CONFLICT"):
            report(bundle)
    else:
        assert len(json.loads(report(bundle))["sessions"]) == 1
