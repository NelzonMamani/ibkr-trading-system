from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.long_horizon_value.deep_value_research import DeepValueReplayCandidate
from src.strategies.long_horizon_value.runner import LongHorizonValueRunner
from src.strategy.strategy_runner import StrategyRunner


def at(value):
    return datetime.fromisoformat(value)


ASSESSMENT = at("2026-12-11T02:15:00+00:00")


@pytest.fixture
def packet():
    return DeepValueReplayCandidate(
        identity=CandidateIdentity("ACME", con_id=123, currency="USD"),
        issuer_cik=1234567,
        filing_symbol="ACME",
        filing_accession="0001234567-26-000001",
        filing_released_at=at("2026-12-08T21:15:00+00:00"),
        review_completed_at=at("2026-12-11T02:10:00+00:00"),
        price_con_id=123,
        price_observed_at=at("2026-12-10T20:59:00+00:00"),
        price=70,
        bear_intrinsic_value=100,
        base_intrinsic_value=120,
        bull_intrinsic_value=150,
        balance_sheet_resilient=True,
        catalyst_path_confirmed=True,
    )


def preview(packet, **context):
    return LongHorizonValueRunner().run({
        "watchlist": [packet], "mode": RunMode.SIM, "session_label": "OVN",
        "timestamp_utc": ASSESSMENT.isoformat(), **context,
    })


@pytest.mark.parametrize(("price", "qualifies"), [(70, True), (70.00000000000001, False), (80, False)])
def test_deep_value_measures_exact_discount_from_bear_case_only(packet, price, qualifies):
    result = preview(replace(packet, price=price))
    report = next(row for row in result["reports"] if row["status"] == "SIM_DEEP_VALUE_OBSERVED")
    assert report["setup_family_id"] == "DEEP_VALUE_MARGIN_OF_SAFETY"
    assert report["conservative_intrinsic_value"] == 100
    assert report["margin_of_safety"] == pytest.approx((100 - price) / 100)
    assert report["meets_discount_threshold"] is qualifies
    assert report["assessed_at"] == ASSESSMENT.isoformat()
    assert report["filing_released_at"] == packet.filing_released_at.isoformat()
    assert report["executable"] is False
    assert result["trade_intents"] == []
    statuses = {row["status"] for row in result["reports"]}
    assert "UNDERWRITING_UNAVAILABLE" in statuses
    assert statuses.isdisjoint({"UNDERWRITING_BATCH_EXECUTED", "FALLBACK_DIAGNOSTIC"})


@pytest.mark.parametrize(("changes", "reason"), [
    ({"price_con_id": 333}, "UNVERIFIED_ISSUER_OR_SECURITY"),
    ({"filing_symbol": "OTHER"}, "UNVERIFIED_ISSUER_OR_SECURITY"),
    ({"filing_accession": "unknown"}, "UNVERIFIED_ISSUER_OR_SECURITY"),
    ({"filing_released_at": at("2026-12-10T21:30:00+00:00")}, "EVIDENCE_UNAVAILABLE_AT_DECISION"),
    ({"review_completed_at": at("2026-12-11T02:16:00+00:00")}, "EVIDENCE_UNAVAILABLE_AT_DECISION"),
    ({"price_observed_at": at("2026-12-11T02:16:00+00:00")}, "EVIDENCE_UNAVAILABLE_AT_DECISION"),
    ({"price_observed_at": at("2026-12-10T20:59:00")}, "EVIDENCE_UNAVAILABLE_AT_DECISION"),
    ({"balance_sheet_resilient": False}, "BALANCE_SHEET_OR_CATALYST_UNVERIFIED"),
    ({"catalyst_path_confirmed": None}, "BALANCE_SHEET_OR_CATALYST_UNVERIFIED"),
    ({"bear_intrinsic_value": None}, "INVALID_VALUATION_SCENARIOS_OR_PRICE"),
    ({"bear_intrinsic_value": 121}, "INVALID_VALUATION_SCENARIOS_OR_PRICE"),
    ({"price": float("inf")}, "INVALID_VALUATION_SCENARIOS_OR_PRICE"),
])
def test_deep_value_rejects_incoherent_evidence(packet, changes, reason):
    result = preview(replace(packet, **changes))
    report = next(row for row in result["reports"] if row["status"] == "SIM_DEEP_VALUE_REJECTED")
    assert report["reason"] == reason
    assert result["trade_intents"] == []


@pytest.mark.parametrize(("release", "review", "price", "eligible"), [
    ((15, 1), (45, 0), (50, 1), False),
    ((15, 1), (45, 1), (50, 0), False),
    ((45, 0), (15, 1), (20, 1), True),
    ((15, 1), (45, 1), (50, 1), True),
], ids=["review-before-filing", "price-before-filing", "valid-across-clock-change", "valid-after-clock-change"])
def test_deep_value_orders_repeated_local_times_by_absolute_time(packet, release, review, price, eligible):
    eastern = ZoneInfo("America/New_York")
    released, reviewed, observed = (
        datetime(2026, 11, 1, 1, minute, tzinfo=eastern, fold=fold)
        for minute, fold in (release, review, price)
    )
    candidate = replace(
        packet, filing_released_at=released, review_completed_at=reviewed, price_observed_at=observed,
    )

    result = preview(candidate, timestamp_utc="2026-11-01T07:00:00+00:00")

    report = next(row for row in result["reports"] if row["status"].startswith("SIM_DEEP_VALUE_"))
    if eligible:
        assert report["status"] == "SIM_DEEP_VALUE_OBSERVED"
        assert report["filing_released_at"] == released.isoformat()
        assert report["review_completed_at"] == reviewed.isoformat()
        assert report["price_observed_at"] == observed.isoformat()
    else:
        assert report["status"] == "SIM_DEEP_VALUE_REJECTED"
        assert report["reason"] == "EVIDENCE_UNAVAILABLE_AT_DECISION"
    assert result["trade_intents"] == []

def test_deep_value_cohort_counts_one_copy_of_identical_issuer_evidence(packet):
    result = preview(packet, watchlist=[packet, replace(packet)])
    observations = [row for row in result["reports"] if row["status"] == "SIM_DEEP_VALUE_OBSERVED"]
    assert [row["symbol"] for row in observations] == ["ACME"]
    assert result["trade_intents"] == []


@pytest.mark.parametrize("conflict", ["assessment", "symbol", "contract"])
def test_deep_value_cohort_refuses_conflicting_copies_before_reporting_a_discount(packet, conflict):
    if conflict == "assessment":
        duplicate = replace(packet, price=81)
    elif conflict == "symbol":
        duplicate = replace(packet, identity=replace(packet.identity, symbol="ACME2"), filing_symbol="ACME2")
    else:
        duplicate = replace(packet, identity=replace(packet.identity, con_id=789), price_con_id=789)
    independent = replace(packet, identity=CandidateIdentity("NEXT", 345, currency="USD"),
                          price_con_id=345, filing_symbol="NEXT", issuer_cik=3456789,
                          filing_accession="0003456789-26-000001")

    result = preview(packet, watchlist=[packet, independent, duplicate])

    observations = [row for row in result["reports"] if row["status"] == "SIM_DEEP_VALUE_OBSERVED"]
    refusals = [row for row in result["reports"] if row["status"] == "SIM_DEEP_VALUE_REJECTED"]
    assert [row["symbol"] for row in observations] == ["NEXT"]
    assert {row["symbol"] for row in refusals} == {"ACME", duplicate.symbol}
    assert {row["reason"] for row in refusals} == {"CONFLICTING_ISSUER_RESEARCH"}
    assert result["trade_intents"] == []


@pytest.mark.parametrize("context", [
    {"mode": RunMode.PAPER}, {"mode": RunMode.READ_ONLY}, {"mode": RunMode.LIVE},
    {"session_label": "RTH"}, {"timestamp_utc": "2026-12-10T16:30:00+00:00"},
    {"timestamp_utc": None}, {"timestamp_utc": "0001-01-01T00:00:00+00:00"},
])
def test_deep_value_does_not_infer_closed_sim_scope_from_payload(packet, context):
    result = preview(packet, **context)
    assert result["trade_intents"] == []
    assert {row["status"] for row in result["reports"]}.isdisjoint({
        "SIM_DEEP_VALUE_OBSERVED", "FALLBACK_DIAGNOSTIC",
    })


@pytest.mark.parametrize("timestamp", [None, ASSESSMENT.isoformat()])
def test_registered_long_horizon_value_reports_deep_value_research_without_intent(packet, timestamp, capsys):
    set_config_overrides({
        "SELECTED_STRATEGY": "long_horizon_value", "RUN_MODE": "SIM",
        "LONG_HORIZON_VALUE_STRATEGY_ENABLED": True, "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "SCANNER_DATA_SOURCE": "IBKR", "LIVE_EXECUTION_PROBE_MODE": False,
    })
    try:
        result = StrategyRunner().process(
            strategy_key="long_horizon_value", watchlist=[packet], snapshots={},
            session_label="OVN", session_phase="OVN", timestamp_utc=timestamp, mode=RunMode.SIM,
        )
    finally:
        set_config_overrides(None)
    assert result == []
    witnessed = "[LHV][SIM_OBSERVATION] symbol=ACME setup=DEEP_VALUE_MARGIN_OF_SAFETY" in capsys.readouterr().out
    assert witnessed == (timestamp is not None)
