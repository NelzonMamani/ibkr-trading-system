"""Long Horizon Quality Compounder and public-filing SIM observations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction
import hashlib
import re
from typing import List

from src.config.runtime_config import RunMode
from src.market_data.candidate_identity import CandidateIdentity
from src.models.data_models import PatternResult, TradeIntent
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.intraday_replay import aware_time, opening_replay_window
from .quality_signal import CompounderCandidate, compounder_signal
from src.strategies.common.synthetic_watchlist import synthetic_watchlist_symbols
from src.utils.time_utils import to_ny_time


@dataclass(frozen=True)
class AnnualFilingFact:
    issuer_cik: int
    accession: str
    concept: str
    unit: str
    value: int
    form: str
    filed_on: date
    period_end: date
    period_start: date | None = None


@dataclass(frozen=True)
class IssuerProfitabilityReplayCandidate:
    identity: CandidateIdentity
    issuer_cik: int
    filing_symbol: str
    gross_profit: AnnualFilingFact
    assets: AnnualFilingFact

    @property
    def symbol(self) -> str:
        return self.identity.symbol if isinstance(self.identity, CandidateIdentity) else ""


@dataclass(frozen=True)
class IssuerProfitabilityObservation:
    symbol: str
    issuer_cik: int
    accession: str
    fiscal_year_end: date
    filed_on: date
    gross_profit_to_assets: Fraction


@dataclass(frozen=True)
class IssuerProfitabilityComparisonCandidate:
    previous: IssuerProfitabilityReplayCandidate
    latest: IssuerProfitabilityReplayCandidate

    @property
    def symbol(self) -> str:
        return self.latest.symbol if isinstance(self.latest, IssuerProfitabilityReplayCandidate) else ""


@dataclass(frozen=True)
class IssuerProfitabilityComparison:
    previous: IssuerProfitabilityObservation
    latest: IssuerProfitabilityObservation
    profitability_change: Fraction


def measure_issuer_profitability(
        replay: IssuerProfitabilityReplayCandidate, *, assessed_at: datetime,
) -> IssuerProfitabilityObservation | None:
    """Use matched consolidated annual facts from the same public 10-K filing."""
    assessed = aware_time(assessed_at)
    identity = replay.identity
    gross_profit, assets = replay.gross_profit, replay.assets
    if (assessed is None or not isinstance(identity, CandidateIdentity)
            or not isinstance(identity.symbol, str) or not identity.symbol.strip()
            or not isinstance(replay.filing_symbol, str) or replay.filing_symbol != identity.symbol
            or type(identity.con_id) is not int or identity.con_id <= 0
            or (identity.sec_type, identity.currency) != ("STK", "USD")
            or type(replay.issuer_cik) is not int or replay.issuer_cik <= 0
            or not isinstance(gross_profit, AnnualFilingFact) or not isinstance(assets, AnnualFilingFact)):
        return None

    market_date = to_ny_time(assessed).date()
    for fact, concept in ((gross_profit, "us-gaap:GrossProfit"), (assets, "us-gaap:Assets")):
        if (type(fact.issuer_cik) is not int or fact.issuer_cik != replay.issuer_cik
                or not isinstance(fact.accession, str) or re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", fact.accession) is None
                or (fact.concept, fact.unit, fact.form) != (concept, "USD", "10-K")
                or type(fact.value) is not int or type(fact.filed_on) is not date or type(fact.period_end) is not date
                or not fact.period_end <= fact.filed_on < market_date):
            return None

    if ((gross_profit.accession, gross_profit.filed_on, gross_profit.period_end)
            != (assets.accession, assets.filed_on, assets.period_end)
            or type(gross_profit.period_start) is not date
            or not 335 <= (gross_profit.period_end - gross_profit.period_start).days + 1 <= 395
            or assets.period_start is not None or assets.value <= 0):
        return None

    return IssuerProfitabilityObservation(
        identity.symbol, replay.issuer_cik, gross_profit.accession, gross_profit.period_end,
        gross_profit.filed_on, Fraction(gross_profit.value, assets.value),
    )


def compare_issuer_profitability(
        replay: IssuerProfitabilityComparisonCandidate, *, assessed_at: datetime,
) -> IssuerProfitabilityComparison | None:
    """Compare two as-of annual profitability observations with no fiscal gap."""
    earlier, later = replay.previous, replay.latest
    if not isinstance(earlier, IssuerProfitabilityReplayCandidate) or not isinstance(later, IssuerProfitabilityReplayCandidate):
        return None

    previous = measure_issuer_profitability(earlier, assessed_at=assessed_at)
    latest = measure_issuer_profitability(later, assessed_at=assessed_at)
    if previous is None or latest is None:
        return None
    if (earlier.identity != later.identity or previous.issuer_cik != latest.issuer_cik
            or previous.accession == latest.accession or previous.filed_on >= latest.filed_on
            or (later.gross_profit.period_start - previous.fiscal_year_end).days != 1):
        return None
    return IssuerProfitabilityComparison(
        previous, latest, latest.gross_profit_to_assets - previous.gross_profit_to_assets,
    )


def measure_filing_cohort(
        research: list[IssuerProfitabilityReplayCandidate | IssuerProfitabilityComparisonCandidate],
        *, assessed_at: datetime,
) -> tuple[IssuerProfitabilityObservation | IssuerProfitabilityComparison, ...]:
    """Keep one observation per measurement with consistent facts and security bindings."""
    filing_facts: dict[tuple[int, str], tuple[AnnualFilingFact, AnnualFilingFact]] = {}
    contract_bindings: dict[int, tuple[str, int]] = {}
    conflicting_filings: set[tuple[int, str]] = set()
    conflicting_contracts: set[int] = set()
    measurements: dict[
        IssuerProfitabilityObservation | IssuerProfitabilityComparison, set[tuple[int, int, str]],
    ] = {}
    for candidate in research:
        if isinstance(candidate, IssuerProfitabilityComparisonCandidate):
            result = compare_issuer_profitability(candidate, assessed_at=assessed_at)
            filings = (candidate.previous, candidate.latest)
        else:
            result = measure_issuer_profitability(candidate, assessed_at=assessed_at)
            filings = (candidate,)
        if result is None:
            continue

        dependencies = measurements.setdefault(result, set())
        for filing in filings:
            con_id, issuer_cik = filing.identity.con_id, filing.issuer_cik
            accession = filing.gross_profit.accession
            binding = filing.symbol, issuer_cik
            if contract_bindings.setdefault(con_id, binding) != binding:
                conflicting_contracts.add(con_id)
            key = issuer_cik, accession
            facts = filing.gross_profit, filing.assets
            if filing_facts.setdefault(key, facts) != facts:
                conflicting_filings.add(key)
            dependencies.add((con_id, issuer_cik, accession))
    return tuple(
        result for result, dependencies in measurements.items()
        if not any(con_id in conflicting_contracts or (issuer_cik, accession) in conflicting_filings
                   for con_id, issuer_cik, accession in dependencies)
    )


class LongHorizonQualityCompounderStrategy(BaseStrategy):
    name = "LongHorizonQualityCompounderStrategy"
    trader_type = "INVESTMENT"

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []

    @staticmethod
    def _quality(symbol: str) -> float:
        raw = int(hashlib.sha256(symbol.encode("utf-8")).hexdigest()[:8], 16)
        return raw / 0xFFFFFFFF

    def process_watchlist(self, *, watchlist: List[object], snapshots: dict, session_label: str, timestamp_utc: str, mode: RunMode, session_phase: str) -> List[TradeIntent]:
        if mode != RunMode.SIM:
            return []
        measured = [entry for entry in watchlist if isinstance(entry, CompounderCandidate)]
        if measured:
            now = aware_time(timestamp_utc)
            window = opening_replay_window(now, session_label)
            if window is None:
                return []
            eligible = []
            evidence = {}
            conflicts = set()
            for entry in measured:
                try:
                    signal = compounder_signal(entry, snapshots.get(entry.symbol), window, now)
                    if signal:
                        cid = signal.setup_metadata['con_id']
                        binding = (entry.issuer_cik, entry.symbol, entry.ordinary_shares_per_unit)
                        observed = evidence.setdefault(cid, {})
                        if observed.setdefault('binding', binding) != binding:
                            conflicts.add(cid)
                        for filing in entry.statements:
                            if filing.known_at <= now:
                                facts = tuple(sorted(filing.facts))
                                if observed.setdefault(filing.accession, facts) != facts:
                                    conflicts.add(cid)
                        eligible.append(signal)
                except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError, IndexError):
                    continue
            previous = getattr(self, '_quality_session', '')
            if window.target_session < previous:
                return []
            if window.target_session != previous:
                self._quality_session = window.target_session
                self._quality_seen = set()
            winners: dict[int, TradeIntent] = {}
            for signal in sorted(eligible, key=lambda idea: idea.decision_id):
                con_id = signal.setup_metadata['con_id']
                winner = winners.setdefault(con_id, signal)
                if signal.decision_id == winner.decision_id and signal != winner:
                    conflicts.add(con_id)
            accepted = []
            for con_id, winner in winners.items():
                if con_id not in conflicts and con_id not in self._quality_seen:
                    self._quality_seen.add(con_id)
                    accepted.append(winner)
            return accepted
        research = [entry for entry in watchlist if isinstance(
            entry, (IssuerProfitabilityReplayCandidate, IssuerProfitabilityComparisonCandidate),
        )]
        if research:
            assessed = aware_time(timestamp_utc)
            if assessed is not None:
                for result in measure_filing_cohort(research, assessed_at=assessed):
                    if isinstance(result, IssuerProfitabilityComparison):
                        previous, latest = result.previous, result.latest
                        print(f"[QUALITY][SIM_COMPARISON] symbol={latest.symbol} cik={latest.issuer_cik} "
                              f"previous_accession={previous.accession} latest_accession={latest.accession} "
                              f"gross_profit_to_assets_change={result.profitability_change}")
                    else:
                        print(f"[QUALITY][SIM_OBSERVATION] symbol={result.symbol} cik={result.issuer_cik} "
                              f"period={result.fiscal_year_end.isoformat()} accession={result.accession} "
                              f"gross_profit_to_assets={result.gross_profit_to_assets}")
            return []
        symbols = synthetic_watchlist_symbols(watchlist)
        if not symbols:
            return []

        for symbol in symbols:
            quality = self._quality(symbol)
            if quality >= 0.80:
                return [
                    TradeIntent(
                        symbol=symbol,
                        direction="LONG",
                        strategy_name=self.name,
                        confidence=0.60,
                        rationale=(
                            "reason_code=QUALITY_COMPOUNDER_LONG; synthetic "
                            f"quality={quality:.3f}; horizon=LONG_HORIZON; mode={mode.value}"
                        ),
                        trader_type=self.trader_type,
                        synthetic=True,
                    )
                ]
        return []
