"""Measure P15 setups on qualified adjusted-close receipts. No broker submission."""
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from zoneinfo import ZoneInfo

from src.strategies.common.intraday_replay import aware_time, covered_regular_session_window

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
    assessed_at: datetime | None = None
    valid_until: datetime | None = None
    formation_hedge: tuple[str, float] | None = None


def current_setup(setup, as_of):
    """The decision clock, outcome availability and exchange expiry must agree."""
    if not isinstance(setup, PairSetup):
        return False
    clocks = (setup.formation_known_at, setup.outcome_known_at, setup.assessed_at, as_of, setup.valid_until)
    if any(not isinstance(value, datetime) or value.utcoffset() is None for value in clocks):
        return False
    return (setup.formation_known_at <= setup.outcome_known_at <= setup.assessed_at
            <= as_of < setup.valid_until)


def opportunity_id(setup):
    """One unordered pair and daily signal session, independent of method and input order."""
    first, second = sorted((setup.left_con_id, setup.right_con_id))
    session = setup.assessed_at.astimezone(ZoneInfo("America/New_York")).date()
    return f"P15:{first}:{second}:{session.isoformat()}"


def arbitrate_setups(setups, *, as_of):
    """Choose the first requested matching thesis. Suppress conflicting directions."""
    winners = {}
    conflicts = set()
    for setup in setups:
        if not current_setup(setup, as_of):
            continue
        key = opportunity_id(setup)
        if setup.direction not in ("LONG_LEFT_SHORT_RIGHT", "SHORT_LEFT_LONG_RIGHT"):
            conflicts.add(key)
            continue
        long_con_id = setup.left_con_id if setup.direction == "LONG_LEFT_SHORT_RIGHT" else setup.right_con_id
        existing = winners.get(key)
        if existing is None:
            winners[key] = (long_con_id, setup)
        elif existing[0] != long_con_id:
            conflicts.add(key)
    return tuple(value[1] for key, value in winners.items() if key not in conflicts)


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
    from .classic_pairs import CLASSIC_METHODS, classic_scores, formation_hedge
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
    assessed = aware_time(assessed_at)
    window = covered_regular_session_window(assessed)
    return PairSetup(legs[0].candidate.con_id, legs[1].candidate.con_id, request.method,
                     request.family, trigger, direction, tuple(scores), *times, assessed, window.current_close,
                     formation_hedge(request.method, formation))
