from dataclasses import replace
from datetime import date, datetime, timezone
from fractions import Fraction

import pytest

from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.market_data.candidate_identity import CandidateIdentity
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.long_horizon_quality_compounder.strategy import (
    AnnualFilingFact, IssuerProfitabilityReplayCandidate, measure_issuer_profitability,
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


def _process(replay, *, mode=RunMode.SIM, as_of=AFTER_PUBLIC_FILING):
    set_config_overrides({"SELECTED_STRATEGY": STRATEGY_KEY, "RUN_MODE": mode.value,
                          "LIVE_EXECUTION_PROBE_MODE": False})
    try:
        return StrategyRunner().process(
            strategy_key=STRATEGY_KEY, watchlist=[replay, {"symbol": "F"}], snapshots={},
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
