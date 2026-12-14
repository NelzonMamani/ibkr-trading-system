"""Measure changes in leadership using two frozen, comparable cross-sections."""
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby
from math import isfinite


@dataclass(frozen=True)
class RankedSnapshot:
    method: str
    observed: datetime
    scores: tuple[tuple[int, float], ...]


@dataclass(frozen=True)
class LeadershipChange:
    con_id: int
    prior_percentile: float
    current_percentile: float
    signals: tuple[str, ...]


def _percentiles(snapshot):
    scores = snapshot.scores
    if len(scores) < 2 or any(type(cid) is not int or cid <= 0 or type(score) not in (float, int)
                              or not isfinite(score) for cid, score in scores):
        raise ValueError("two or more distinct contracts with finite scores required")
    if len({cid for cid, _ in scores}) != len(scores):
        raise ValueError("duplicate contract")
    result = {}
    start = 0
    for _, members in groupby(sorted(scores, key=lambda row: row[1]), key=lambda row: row[1]):
        group = list(members)
        percentile = (start + (len(group) - 1) / 2) / (len(scores) - 1)
        result.update((cid, percentile) for cid, _ in group)
        start += len(group)
    return result


def leadership_changes(prior, current, *, as_of, leader_cutoff=.8, minimum_change=.2):
    """Use midranks for ties. Raw scores must have the same meaning on both dates."""
    if not all(isinstance(s, RankedSnapshot) for s in (prior, current)):
        raise ValueError("rank receipts required")
    if (not all(isinstance(t, datetime) and t.utcoffset() is not None
                for t in (prior.observed, current.observed, as_of))
            or not prior.observed < current.observed <= as_of
            or not prior.method or current.method != prior.method
            or not .5 < leader_cutoff <= 1 or not 0 < minimum_change <= 1):
        raise ValueError("incomparable snapshots or thresholds")
    before, after = _percentiles(prior), _percentiles(current)
    if before.keys() != after.keys():
        raise ValueError("use a comparable point-in-time universe for rank transitions")
    changes = []
    for cid in sorted(after):
        old, new = before[cid], after[cid]
        signals = []
        if new >= leader_cutoff:
            signals.append("PERSISTENT_LEADER" if old >= leader_cutoff else "NEW_LEADER")
        if new - old >= minimum_change:
            signals.append("RANK_IMPROVEMENT")
        if old - new >= minimum_change:
            signals.append("RANK_DETERIORATION")
        if old >= leader_cutoff > new:
            signals.append("LEADER_EXIT")
        changes.append(LeadershipChange(cid, old, new, tuple(signals)))
    return tuple(changes)
