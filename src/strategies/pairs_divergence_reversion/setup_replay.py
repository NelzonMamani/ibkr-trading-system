"""Measure P15 setups on qualified adjusted-close receipts. No broker submission."""
from dataclasses import dataclass
from datetime import datetime
from math import isfinite

from .research import PairedAdjustedCloseCandidate, PairResearchLeg, bound_close_panels


@dataclass(frozen=True)
class PairSetupRequest:
    pair: PairedAdjustedCloseCandidate
    method: str
    family: str
    factor: PairResearchLeg | None = None
    entry_threshold: float = 2.0
    divergence_threshold: float = 1.0
    peers: tuple[PairResearchLeg, ...] = ()


@dataclass(frozen=True)
class PairSetup:
    left_con_id: int
    right_con_id: int
    method: str
    family: str
    trigger: str
    direction: str
    scores: tuple[float, ...]
    formation_known_at: datetime
    outcome_known_at: datetime


def qualified_trigger(family, scores, *, entry_threshold, divergence_threshold):
    if (not scores or not all(type(v) in (float, int) and isfinite(v) for v in scores)
            or not all(type(v) in (float, int) and isfinite(v) for v in (entry_threshold, divergence_threshold))
            or not 0 < divergence_threshold < entry_threshold):
        return None
    latest = scores[-1]
    if len(scores) >= 2:
        prior = scores[-2]
        if family == "SF_PAIR_DIVERGENCE" and abs(prior) < divergence_threshold <= abs(latest):
            return "08_XL_RANGE_BREAK"
        if family == "SF_ZSCORE_EXTREME" and abs(prior) < entry_threshold <= abs(latest):
            return "10_XL_MEASURED_MOVE"
        if family == "SF_SPREAD_REVERSION" and prior * latest > 0 and abs(prior) >= entry_threshold > abs(latest):
            return "08_XL_RANGE_BREAK"
    if family == "SF_MEAN_REVERSION_SEQUENCE" and len(scores) >= 3:
        extreme, turn = scores[-3:-1]
        if (abs(extreme) >= entry_threshold and extreme * turn > 0 and turn * latest > 0
                and abs(extreme) > abs(turn) > abs(latest) and abs(latest) < entry_threshold):
            return "10_XL_MEASURED_MOVE"
    return None


def assess_pair_setup(request, *, assessed_at):
    from .classic_pairs import CLASSIC_METHODS, classic_scores
    from .dynamic import DYNAMIC_METHODS, dynamic_scores
    from .dependence import copula_scores, factor_scores

    if not isinstance(request, PairSetupRequest) or not isinstance(request.pair, PairedAdjustedCloseCandidate):
        return None
    if not isinstance(request.method, str):
        return None
    legs = (request.pair.left, request.pair.right)
    if request.method == "PCA_RESIDUAL":
        from .dependence import pca_scores
        if request.factor is not None or not isinstance(request.peers, tuple) or len(request.peers) < 2:
            return None
        legs += request.peers
        score = pca_scores
    elif request.peers:
        return None
    elif request.method == "SECTOR_RESIDUAL":
        legs += (request.factor,)
        score = factor_scores
    elif request.factor is not None:
        return None
    elif request.method in CLASSIC_METHODS:
        score = classic_scores
    elif request.method in DYNAMIC_METHODS:
        score = dynamic_scores
    elif request.method == "GAUSSIAN_COPULA":
        score = copula_scores
    else:
        return None
    times = bound_close_panels(legs, assessed_at)
    if times is None:
        return None
    formation = tuple(tuple(bar.close for bar in bars) for bars in zip(*(leg.formation for leg in legs)))
    outcomes = tuple(tuple(bar.close for bar in bars) for bars in zip(*(leg.outcomes for leg in legs)))
    scores = score(request.method, formation, outcomes)
    trigger = qualified_trigger(request.family, scores, entry_threshold=request.entry_threshold,
                                divergence_threshold=request.divergence_threshold)
    if trigger is None:
        return None
    direction = "SHORT_LEFT_LONG_RIGHT" if scores[-1] > 0 else "LONG_LEFT_SHORT_RIGHT"
    return PairSetup(legs[0].candidate.con_id, legs[1].candidate.con_id, request.method,
                     request.family, trigger, direction, tuple(scores), *times)
