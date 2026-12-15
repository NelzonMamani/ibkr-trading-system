"""Cross-sectional long-only group sleeves, conditional on a supplied point-in-time universe."""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from math import isclose, isfinite
from statistics import fmean


GROUP_METHODS = frozenset({
    "SECTOR_ROTATION", "INDUSTRY_ROTATION", "SECTOR_NEUTRAL_LEADERS", "HIERARCHICAL_ROTATION",
})


@dataclass(frozen=True)
class Classification:
    con_id: int
    sector: str
    industry: str
    known_at: datetime
    effective_from: datetime
    effective_until: datetime | None = None


@dataclass(frozen=True)
class GroupPick:
    con_id: int
    sector: str
    industry: str
    target_weight: float
    score: float
    group_score: float


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _number(value):
    try:
        return type(value) in (float, int) and isfinite(value)
    except OverflowError:
        return False


def _group_mean(scores, members):
    try:
        return fmean(scores[cid] for cid in members)
    except OverflowError:
        # The sum can overflow even when the average is representable.
        return float(sum(Fraction(scores[cid]) for cid in members) / len(members))


def group_rotation(method, scores, classifications, *, as_of, top_groups=1,
                   names_per_group=1, industries_per_sector=1, min_members=2, sector_weights=None):
    """Select weighted names using the exact classification vintage supplied for this decision.

    An empty tuple means the universe cannot form the requested portfolio. For the
    neutral variant sector_weights is the caller's point-in-time benchmark mix.
    Its default is an equal-sector benchmark. Other methods equal-weight sleeves.
    """
    if (method not in GROUP_METHODS or not isinstance(scores, Mapping) or not scores
            or not _aware(as_of) or not isinstance(classifications, (tuple, list))
            or not all(type(v) is int and v > 0 for v in (top_groups, names_per_group,
                                                            industries_per_sector, min_members))
            or not all(type(k) is int and k > 0 and _number(v) for k, v in scores.items())):
        return ()
    by_id = {}
    sectors, industries = defaultdict(list), defaultdict(list)
    for row in classifications:
        if (not isinstance(row, Classification) or type(row.con_id) is not int or row.con_id not in scores
                or row.con_id in by_id or not all(isinstance(s, str) and s.strip() for s in (row.sector, row.industry))
                or not all(_aware(t) and t <= as_of for t in (row.known_at, row.effective_from))
                or (row.effective_until is not None and
                    (not _aware(row.effective_until) or as_of >= row.effective_until))):
            return ()
        by_id[row.con_id] = row
        sectors[row.sector].append(row.con_id)
        industries[(row.sector, row.industry)].append(row.con_id)
    if set(scores) != set(by_id) or (sector_weights is not None and method != "SECTOR_NEUTRAL_LEADERS"):
        return ()

    def leaders(members):
        return sorted(members, key=lambda cid: (-scores[cid], cid))

    def ranked(groups):
        return sorted(((key, _group_mean(scores, members))
                       for key, members in groups.items() if len(members) >= min_members),
                      key=lambda pair: (-pair[1], pair[0]))

    picks = []

    def allocate(members, weight, group_score):
        for cid in members:
            row = by_id[cid]
            picks.append(GroupPick(cid, row.sector, row.industry, weight / len(members),
                                   scores[cid], group_score))

    if method == "SECTOR_NEUTRAL_LEADERS":
        weights = sector_weights if sector_weights is not None else {s: 1 / len(sectors) for s in sectors}
        if (not isinstance(weights, Mapping) or set(weights) != set(sectors)
                or not all(_number(w) and w > 0 for w in weights.values())):
            return ()
        total_weight = sum(weights.values())
        if not _number(total_weight) or not isclose(total_weight, 1, abs_tol=1e-10):
            return ()
        for sector in sorted(sectors):
            members = sectors[sector]
            if len(members) < max(names_per_group, min_members):
                return ()
            allocate(leaders(members)[:names_per_group], weights[sector], _group_mean(scores, members))
    else:
        groups = industries if method == "INDUSTRY_ROTATION" else sectors
        ranked_groups = ranked(groups)
        if len(ranked_groups) < top_groups:
            return ()
        for key, strength in ranked_groups[:top_groups]:
            if method == "HIERARCHICAL_ROTATION":
                children = {k: v for k, v in industries.items() if k[0] == key and len(v) >= names_per_group}
                chosen = ranked(children)[:industries_per_sector]
                if len(chosen) != industries_per_sector:
                    return ()
                for industry, industry_score in chosen:
                    allocate(leaders(children[industry])[:names_per_group],
                             1 / (top_groups * industries_per_sector), industry_score)
            else:
                allocate(leaders(groups[key]), 1 / top_groups, strength)
    return tuple(picks)


ETF_PROXY_METHODS = frozenset({"SECTOR_ETF_ROTATION", "INDUSTRY_ETF_ROTATION"})


@dataclass(frozen=True)
class ETFProxy:
    con_id: int
    sector: str
    industry: str
    benchmark: str
    category: str  # SECTOR or INDUSTRY, supplied from point-in-time fund classification
    exposure_multiple: float
    known_at: datetime
    effective_from: datetime
    effective_until: datetime | None = None


def proxy_rotation(method, scores, eligible_proxies, *, as_of, top_groups=1):
    """Rank investable proxies directly. Each group and benchmark gets one representative."""
    if (method not in ETF_PROXY_METHODS or not isinstance(scores, Mapping) or not _aware(as_of)
            or not isinstance(eligible_proxies, (list, tuple))
            or type(top_groups) is not int or not 1 <= top_groups <= len(scores)
            or not all(type(cid) is int and cid > 0 and _number(score) for cid, score in scores.items())):
        return ()
    category = "SECTOR" if method == "SECTOR_ETF_ROTATION" else "INDUSTRY"
    by_id, groups, benchmarks = {}, set(), set()
    for row in eligible_proxies:
        if (not isinstance(row, ETFProxy) or type(row.con_id) is not int or row.con_id not in scores
                or row.category != category or not _number(row.exposure_multiple) or row.exposure_multiple != 1
                or not isinstance(row.industry, str)
                or not all(isinstance(s, str) and s.strip() for s in (row.sector, row.benchmark))
                or (category == "INDUSTRY" and not row.industry.strip())
                or not all(_aware(t) and t <= as_of for t in (row.known_at, row.effective_from))
                or (row.effective_until is not None and
                    (not _aware(row.effective_until) or as_of >= row.effective_until))):
            return ()
        group = (row.sector, row.industry if category == "INDUSTRY" else "")
        if row.con_id in by_id or group in groups or row.benchmark in benchmarks:
            return ()
        groups.add(group)
        benchmarks.add(row.benchmark)
        by_id[row.con_id] = row
    if set(scores) != set(by_id) or len(scores) < 2:
        return ()
    return tuple(GroupPick(cid, by_id[cid].sector, by_id[cid].industry, 1/top_groups,
                           scores[cid], scores[cid])
                 for cid in sorted(scores, key=lambda cid: (-scores[cid], cid))[:top_groups])
