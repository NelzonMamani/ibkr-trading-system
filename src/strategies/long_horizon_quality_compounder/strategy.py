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
from src.strategies.common.intraday_replay import aware_time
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
        research = [entry for entry in watchlist if isinstance(entry, IssuerProfitabilityReplayCandidate)]
        if research:
            assessed = aware_time(timestamp_utc)
            if assessed is not None:
                for replay in research:
                    result = measure_issuer_profitability(replay, assessed_at=assessed)
                    if result is not None:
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
