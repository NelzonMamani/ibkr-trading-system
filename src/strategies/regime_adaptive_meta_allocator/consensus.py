"""Concordance of independently specified breadth, credit-spread and benchmark-volatility votes."""
from dataclasses import dataclass

from . import latent_regimes, macro_regimes, market_regimes


@dataclass(frozen=True)
class ConsensusEvidence:
    breadth: market_regimes.MarketPanel
    credit: tuple
    volatility: latent_regimes.LatentReceipt


METHODS = frozenset({"CONSENSUS_RISK_ON", "CONSENSUS_RISK_OFF", "CONSENSUS_DISAGREEMENT"})


def classify(method, receipt, *, as_of):
    """Three directional votes needed. Mixed votes explicitly select cash; absent facts give no decision."""
    if not isinstance(method,str) or method not in METHODS or not isinstance(receipt, ConsensusEvidence):
        return None
    if (not isinstance(receipt.breadth, market_regimes.MarketPanel)
            or not isinstance(receipt.volatility, latent_regimes.LatentReceipt)
            or receipt.breadth.benchmark_id != receipt.volatility.con_id):
        return None
    breadth = market_regimes.classify("BREADTH_PARTICIPATION", receipt.breadth, as_of=as_of)
    credit = (macro_regimes.macro_state("CREDIT_WIDENING", receipt.credit, as_of=as_of)
              or macro_regimes.macro_state("CREDIT_NARROWING", receipt.credit, as_of=as_of))
    vol = (latent_regimes.classify("HMM_STRESS_POSTERIOR", receipt.volatility, as_of=as_of)
           or latent_regimes.classify("HMM_CALM_POSTERIOR", receipt.volatility, as_of=as_of))
    votes = {breadth, credit, vol}
    if not votes <= {"RISK_ON", "RISK_OFF"}:
        return None
    if method == "CONSENSUS_RISK_ON" and votes == {"RISK_ON"}:
        return "RISK_ON"
    if method == "CONSENSUS_RISK_OFF" and votes == {"RISK_OFF"}:
        return "RISK_OFF"
    if method == "CONSENSUS_DISAGREEMENT" and len(votes) == 2:
        return "NEUTRAL"
    return None
