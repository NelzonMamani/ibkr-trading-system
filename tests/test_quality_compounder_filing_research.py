from dataclasses import replace
from datetime import date, datetime, timezone
from fractions import Fraction

import pytest

from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.market_data.candidate_identity import CandidateIdentity
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.long_horizon_quality_compounder.strategy import (
    AnnualFilingFact, IssuerProfitabilityComparisonCandidate, IssuerProfitabilityReplayCandidate,
    compare_issuer_profitability, measure_issuer_profitability,
)
from test_sim_market_replay import forbid_broker


STRATEGY_KEY = "long_horizon_quality_compounder"
CIK = 320193
ACCESSION = "0000320193-24-000123"
FISCAL_YEAR_END = date(2024, 9, 28)
FILED_ON = date(2024, 11, 1)
AFTER_PUBLIC_FILING = datetime(2024, 11, 4, 14, 40, tzinfo=timezone.utc)


@pytest.fixture
def annual_filing():
    # Consolidated statements of operations and balance sheets, USD millions.
    # https://www.sec.gov/Archives/edgar/data/320193/000032019324000123/aapl-20240928.htm
    gross = AnnualFilingFact(CIK, ACCESSION, "us-gaap:GrossProfit", "USD", 180_683_000_000,
                             "10-K", FILED_ON, FISCAL_YEAR_END, date(2023, 10, 1))
    assets = AnnualFilingFact(CIK, ACCESSION, "us-gaap:Assets", "USD", 364_980_000_000,
                               "10-K", FILED_ON, FISCAL_YEAR_END)
    # The broker-side contract number is a fixture. The issuer facts are public.
    return IssuerProfitabilityReplayCandidate(CandidateIdentity("AAPL", con_id=42, sec_type="STK", currency="USD"),
                                               CIK, "AAPL", gross, assets)


def _process(replay, *, others=(), mode=RunMode.SIM, as_of=AFTER_PUBLIC_FILING):
    set_config_overrides({"SELECTED_STRATEGY": STRATEGY_KEY, "RUN_MODE": mode.value,
                          "LIVE_EXECUTION_PROBE_MODE": False})
    try:
        return StrategyRunner().process(
            strategy_key=STRATEGY_KEY, watchlist=[replay, *others, {"symbol": "F"}], snapshots={},
            mode=mode, session_label="RTH", session_phase="RTH_OPEN", timestamp_utc=as_of.isoformat(),
        )
    finally:
        set_config_overrides(None)


def test_p19_reports_same_filing_profitability_without_creating_an_intent(annual_filing, capsys):
    observation = measure_issuer_profitability(annual_filing, assessed_at=AFTER_PUBLIC_FILING)
    assert observation.accession == ACCESSION and observation.issuer_cik == CIK
    assert observation.fiscal_year_end == FISCAL_YEAR_END and observation.filed_on == FILED_ON
    assert observation.gross_profit_to_assets == Fraction(180683, 364980)
    assert _process(annual_filing) == []
    assert "[QUALITY][SIM_OBSERVATION] symbol=AAPL cik=320193" in capsys.readouterr().out


@pytest.mark.parametrize("side, changes", [
    ("assets", {"issuer_cik": 5172}), ("assets", {"accession": "0000320193-25-000001"}),
    ("assets", {"period_end": date(2023, 9, 30)}), ("assets", {"unit": "EUR"}),
    ("assets", {"value": 0}), ("assets", {"value": True}),
    ("assets", {"form": "10-Q"}), ("assets", {"concept": "us-gaap:AssetsCurrent"}),
    ("assets", {"period_start": date(2023, 10, 1)}), ("assets", {"filed_on": date(2024, 11, 2)}),
    ("gross_profit", {"period_start": date(2024, 7, 1)}),
])
def test_p19_refuses_mismatched_or_unusable_filing_facts(annual_filing, side, changes, capsys):
    bad = replace(annual_filing, **{side: replace(getattr(annual_filing, side), **changes)})
    assert measure_issuer_profitability(bad, assessed_at=AFTER_PUBLIC_FILING) is None
    assert _process(bad) == []
    assert "[QUALITY][SIM_OBSERVATION]" not in capsys.readouterr().out


def test_p19_date_only_filing_evidence_cannot_authorize_same_day_observation(annual_filing):
    before_filing = datetime(2024, 10, 31, 20, tzinfo=timezone.utc)
    same_day = datetime(2024, 11, 2, 3, tzinfo=timezone.utc)
    assert measure_issuer_profitability(annual_filing, assessed_at=before_filing) is None
    assert measure_issuer_profitability(annual_filing, assessed_at=same_day) is None


def test_p19_requires_the_filing_symbol_and_selected_contract_to_agree(annual_filing):
    foreign = replace(annual_filing, identity=replace(annual_filing.identity, symbol="FOREIGN"))
    assert measure_issuer_profitability(foreign, assessed_at=AFTER_PUBLIC_FILING) is None


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY])
def test_p19_research_observations_are_sim_only(annual_filing, mode, capsys):
    assert _process(annual_filing, mode=mode) == []
    assert "[QUALITY][SIM_OBSERVATION]" not in capsys.readouterr().out


@pytest.fixture
def contiguous_filings(annual_filing):
    # The earlier facts are synthetic inputs for testing fiscal continuity.
    prior_fiscal_end = date(2023, 9, 30)
    prior_accession = "0000320193-23-000001"
    prior_filed_on = date(2023, 11, 3)
    previous = replace(
        annual_filing,
        gross_profit=replace(
            annual_filing.gross_profit, accession=prior_accession, value=150_000_000_000,
            filed_on=prior_filed_on, period_start=date(2022, 9, 25), period_end=prior_fiscal_end,
        ),
        assets=replace(
            annual_filing.assets, accession=prior_accession, value=350_000_000_000,
            filed_on=prior_filed_on, period_end=prior_fiscal_end,
        ),
    )
    return IssuerProfitabilityComparisonCandidate(previous, annual_filing)


def test_p19_registered_strategy_compares_contiguous_asof_fiscal_years(contiguous_filings, capsys):
    result = compare_issuer_profitability(contiguous_filings, assessed_at=AFTER_PUBLIC_FILING)
    assert result.previous.gross_profit_to_assets == Fraction(3, 7)
    assert result.latest.gross_profit_to_assets == Fraction(180683, 364980)
    assert result.profitability_change == Fraction(180683, 364980) - Fraction(3, 7)
    assert _process(contiguous_filings) == []
    assert f"latest_accession={ACCESSION}" in capsys.readouterr().out


@pytest.mark.parametrize("fault", ["gap", "overlap", "different_contract", "same_accession", "future"])
def test_p19_profitability_comparison_refuses_unmatched_periods_or_future_filings(contiguous_filings, fault, capsys):
    previous, latest = contiguous_filings.previous, contiguous_filings.latest
    assessed = AFTER_PUBLIC_FILING
    if fault == "gap":
        latest = replace(latest, gross_profit=replace(latest.gross_profit, period_start=date(2023, 10, 2)))
    elif fault == "overlap":
        latest = replace(latest, gross_profit=replace(latest.gross_profit, period_start=date(2023, 9, 30)))
    elif fault == "different_contract":
        previous = replace(previous, identity=replace(previous.identity, con_id=55))
    elif fault == "same_accession":
        previous = replace(previous, gross_profit=replace(previous.gross_profit, accession=ACCESSION),
                           assets=replace(previous.assets, accession=ACCESSION))
    else:
        assessed = datetime(2024, 10, 30, 14, 40, tzinfo=timezone.utc)
    invalid = IssuerProfitabilityComparisonCandidate(previous, latest)
    assert compare_issuer_profitability(invalid, assessed_at=assessed) is None
    assert _process(invalid, as_of=assessed) == []
    assert "[QUALITY][SIM_COMPARISON]" not in capsys.readouterr().out


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY])
def test_p19_profitability_comparison_is_only_available_to_sim(contiguous_filings, capsys, mode):
    assert _process(contiguous_filings, mode=mode) == []
    assert "[QUALITY][SIM_COMPARISON]" not in capsys.readouterr().out


def test_p19_conflicting_copies_of_one_filing_suppress_its_observation_and_comparison(contiguous_filings, capsys):
    filing = contiguous_filings.latest
    conflict = replace(filing, gross_profit=replace(filing.gross_profit, value=1))
    assert _process(contiguous_filings, others=(filing, conflict, contiguous_filings.previous)) == []
    output = capsys.readouterr().out
    assert "[QUALITY][SIM_COMPARISON]" not in output
    assert f"accession={ACCESSION}" not in output
    assert f"accession={contiguous_filings.previous.gross_profit.accession}" in output


def test_p19_identical_copies_of_one_filing_are_observed_once(annual_filing, capsys):
    assert _process(annual_filing, others=(replace(annual_filing),)) == []
    assert capsys.readouterr().out.count("[QUALITY][SIM_OBSERVATION]") == 1


@pytest.mark.parametrize("conflict", ["issuer", "symbol"])
def test_p19_conflicting_contract_bindings_suppress_dependent_filing_measurements(contiguous_filings, capsys, conflict):
    filing = contiguous_filings.latest
    conflicting = replace(filing, identity=replace(filing.identity, symbol="SAMEID"), filing_symbol="SAMEID")
    if conflict == "issuer":
        issuer = 5172
        accession = "0000005172-24-000001"
        conflicting = replace(
            filing, issuer_cik=issuer,
            gross_profit=replace(filing.gross_profit, issuer_cik=issuer, accession=accession),
            assets=replace(filing.assets, issuer_cik=issuer, accession=accession),
        )
    other_class = replace(
        filing, identity=replace(filing.identity, con_id=55, symbol="OTHER"), filing_symbol="OTHER",
    )
    assert measure_issuer_profitability(conflicting, assessed_at=AFTER_PUBLIC_FILING) is not None
    assert _process(contiguous_filings, others=(filing, conflicting, other_class)) == []
    output = capsys.readouterr().out
    assert "[QUALITY][SIM_COMPARISON]" not in output
    observations = [line for line in output.splitlines() if line.startswith("[QUALITY][SIM_OBSERVATION]")]
    assert len(observations) == 1
    assert f"symbol=OTHER cik={CIK}" in observations[0]
