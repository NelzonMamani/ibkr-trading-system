"""Chronological, top-one pair evaluation on supplied point-in-time SIM receipts.

Each fold selects one pair before the first outcome session. Fixed holding windows
avoid using future convergence to choose exit times. Signals and portfolio sizing
are separate concerns. Cash P&L is reported only for modeled completed round trips.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta

from src.strategies.common.intraday_replay import covered_replay_close_sessions
from .distance_selection import FormationLeg, rank_distance_universe
from .paired_replay import ClosedPair, LegQuote, ShortLocate, close_pair, open_from_setup
from .research import PairResearchLeg, PairedAdjustedCloseCandidate
from .setup_replay import PairSetupRequest, assess_pair_setup


@dataclass(frozen=True)
class PairFold:
    selected_at: datetime
    decision_at: datetime
    legs: tuple[PairResearchLeg, ...]
    entry_quotes: tuple[LegQuote, ...]
    exit_quotes: tuple[LegQuote, ...]
    locates: tuple[ShortLocate, ...]
    factor: PairResearchLeg | None = None
    peers: tuple[PairResearchLeg, ...] = ()


@dataclass(frozen=True)
class FoldResult:
    selected_at: datetime
    decision_at: datetime
    pair: tuple[int, int] | None
    status: str
    outcome: ClosedPair | None = None


def _unique(records, con_id):
    matching = [r for r in records if r.con_id == con_id]
    return matching[0] if len(matching) == 1 else None


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def evaluate_folds(folds, *, method, family, left_lots, right_lots, fee_per_share,
                   holding_period, minimum_sessions=20):
    """Return one row per supplied fold, rejecting overlap and preserving unresolved exits."""
    if not isinstance(holding_period, timedelta) or holding_period <= timedelta(0):
        raise ValueError("fixed positive holding period required")
    results = []
    previous_end = None
    unresolved = False
    for fold in folds:
        if (not _aware(fold.selected_at) or not _aware(fold.decision_at)
                or fold.selected_at >= fold.decision_at
                or previous_end is not None and fold.selected_at <= previous_end):
            raise ValueError("folds must have chronological non-overlapping evaluation windows")
        previous_end = fold.decision_at + holding_period
        ranking = rank_distance_universe(
            [FormationLeg(leg.candidate, leg.formation) for leg in fold.legs],
            as_of=fold.selected_at, minimum_sessions=minimum_sessions)
        pair = None
        outcome = None
        if unresolved:
            status = "PRIOR_EXIT_UNRESOLVED"
        elif not ranking:
            status = "UNIVERSE_UNQUALIFIED"
        else:
            pair = ranking[0].left_con_id, ranking[0].right_con_id
            members = {leg.candidate.con_id: leg for leg in fold.legs}
            legs = PairedAdjustedCloseCandidate(*(members[i] for i in pair))
            sessions = covered_replay_close_sessions((legs.left.formation[-1].timestamp,) + tuple(b.timestamp for b in legs.left.outcomes))
            if not sessions or fold.selected_at > sessions[0].current_open:
                raise ValueError("selection must precede the first outcome session")
            request = PairSetupRequest(legs, method, family, factor=fold.factor, peers=fold.peers)
            signal = assess_pair_setup(request, assessed_at=fold.decision_at)
            if signal is None:
                status = "NO_QUALIFIED_SIGNAL"
            else:
                short_id = pair[0] if signal.direction == "SHORT_LEFT_LONG_RIGHT" else pair[1]
                opened = open_from_setup(signal, *(_unique(fold.entry_quotes, i) for i in pair),
                                         left_lots=left_lots, right_lots=right_lots,
                                         as_of=fold.decision_at, locate=_unique(fold.locates, short_id),
                                         fee_per_share=fee_per_share)
                if opened is None:
                    status = "ENTRY_UNFILLED"
                else:
                    outcome = close_pair(opened, *(_unique(fold.exit_quotes, i) for i in pair),
                                         as_of=previous_end)
                    unresolved = outcome is None
                    status = "EXIT_UNRESOLVED" if unresolved else "CLOSED"
        results.append(FoldResult(fold.selected_at, fold.decision_at, pair, status, outcome))
    return tuple(results)
