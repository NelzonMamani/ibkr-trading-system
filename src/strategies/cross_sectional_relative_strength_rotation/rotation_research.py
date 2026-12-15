"""Contract-bound, first-session-of-month rotation research on prior-close evidence."""
from dataclasses import dataclass, replace
from datetime import datetime
from math import isfinite
from statistics import fmean, pstdev

from src.ibkr.market_data_client import HistoricalDataResult
from src.scanner.result_models import CandidateMetrics
from src.strategies.common.intraday_replay import (
    bound_adjusted_replay_daily_history, covered_replay_close_sessions, opening_replay_window,
)
from .classic_scores import CLASSIC_METHODS, classic_scores
from .extended_scores import EXTENDED_METHODS, extended_score
from .group_rotation import Classification, ETF_PROXY_METHODS, group_rotation, proxy_rotation
from .regime import REGIME_METHODS, allow_regime
from .volume_momentum import volume_momentum_score
from .leadership import RankedSnapshot, leadership_changes
from .portfolio import RotationBook, rebalance_rotation, valid_rotation_universe


@dataclass(frozen=True)
class MemberHistory:
    candidate: CandidateMetrics
    daily_history: HistoricalDataResult


@dataclass(frozen=True)
class RotationRequest:
    members: tuple[MemberHistory, ...]
    declared_ids: frozenset[int]
    membership_known_at: datetime
    family: str
    method: str
    target_count: int = 1
    benchmark: MemberHistory | None = None
    cash_reference: MemberHistory | None = None
    group: str | None = None
    classifications: tuple[Classification, ...] = ()
    proxies: tuple = ()
    top_groups: int = 1
    names_per_group: int = 1
    industries_per_sector: int = 1
    minimum_group_members: int = 2
    regime: str | None = None
    leadership: str | None = None
    previous_ranks: RankedSnapshot | None = None


@dataclass(frozen=True)
class RotationSelection:
    family: str
    method: str
    ranked_at: datetime
    valid_until: datetime
    scores: RankedSnapshot
    ranked: tuple[int, ...]
    target_count: int
    weak: tuple[int, ...] = ()
    weights: tuple[tuple[int, float], ...] = ()
    risk_off: bool = False


LEADER = "SF_RELATIVE_STRENGTH_LEADER"
WEAK = "SF_RELATIVE_WEAKNESS_LEADER"
ROTATION = "SF_CROSS_SECTIONAL_RELATIVE_STRENGTH_ROTATION"
MACRO = "SF_MACRO_REGIME_SHIFT"


def _bound(member, window):
    if not isinstance(member, MemberHistory) or not isinstance(member.candidate, CandidateMetrics):
        return None
    row, history = member.candidate, member.daily_history
    if (type(row.con_id) is not int or row.con_id <= 0 or not isinstance(row.symbol, str) or not row.symbol.strip()
            or row.data_quality_ok is not True or row.data_integrity_flags or row.data_quality_flags):
        return None
    times = bound_adjusted_replay_daily_history(history, row=row, assessed_at=window.current_open)
    if times is None or times[0] < window.previous_close or len(history) < 2:
        return None
    dates = tuple(bar.timestamp for bar in history)
    if dates[-1] != window.previous_close:
        return None
    return dates, tuple(b.close for b in history), tuple(b.high for b in history)


def measure_rotation(request, as_of):
    if not isinstance(request, RotationRequest) or not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        return None
    window = opening_replay_window(as_of, "RTH_OPEN")
    if (window is None or window.target_session[:7] == window.previous_session[:7]
            or not isinstance(request.membership_known_at, datetime) or request.membership_known_at.utcoffset() is None
            or request.membership_known_at > window.previous_close
            or not valid_rotation_universe(request.declared_ids) or len(request.declared_ids) < 2
            or type(request.target_count) is not int or not 1 <= request.target_count <= len(request.declared_ids)
            or request.family not in (LEADER, WEAK, ROTATION, MACRO) or not isinstance(request.method, str)):
        return None
    closes, highs, symbols, dates = {}, {}, set(), None
    for member in request.members:
        sample = _bound(member, window)
        if sample is None:
            return None
        times, prices, peaks = sample
        cid, symbol = member.candidate.con_id, member.candidate.symbol.strip().upper()
        if cid in closes or symbol in symbols or (dates is not None and times != dates):
            return None
        closes[cid], highs[cid], dates = prices, peaks, times
        symbols.add(symbol)
    if closes.keys() != request.declared_ids or not covered_replay_close_sessions(dates):
        return None
    references = []
    for member in (request.benchmark, request.cash_reference):
        if member is None:
            references.append(None)
            continue
        sample = _bound(member, window)
        if sample is None or sample[0] != dates:
            return None
        if member.candidate.con_id in closes and sample[1] != closes[member.candidate.con_id]:
            return None
        references.append(sample[1])
    benchmark, cash = references
    if request.method == "VOL_ADJUSTED_20":
        if len(dates) < 21:
            return None
        scores = {}
        for cid, values in closes.items():
            returns = [b/a-1 for a,b in zip(values[-21:-1],values[-20:])]
            scores[cid] = fmean(returns)/(pstdev(returns)+1e-6)
    elif request.method == "VOLUME_CONFIRMED_MOMENTUM":
        scores = {}
        for member in request.members:
            cid = member.candidate.con_id
            value = volume_momentum_score(closes[cid], tuple(bar.volume for bar in member.daily_history))
            if value is None:
                return None
            if value > 0:
                scores[cid] = value
    elif request.method in CLASSIC_METHODS:
        rf = None if request.method != "EXCESS_SHARPE_63" or cash is None else [
            b/a-1 for a,b in zip(cash, cash[1:])]
        scores = classic_scores(request.method, closes, risk_free_returns=rf)
    elif request.method in EXTENDED_METHODS:
        scores = {}
        for cid, values in closes.items():
            score = extended_score(request.method, values, benchmark_closes=benchmark, highs=highs[cid])
            if score is None:
                # The two positive-winner selectors have a valid exclusion for
                # nonwinners. Other missing observations invalidate the cohort.
                if (request.method == "FROG_IN_PAN" and len(values) >= 253 and values[-22] <= values[-253]
                        or request.method in ("RS_LINE_BREAKOUT","RS_LINE_RECLAIM") and benchmark is not None and len(values) >= (65 if request.method == "RS_LINE_BREAKOUT" else 51)
                        or request.method == "MOMENTUM_ACCELERATION" and len(values) >= 127 and values[-1] <= values[-64]):
                    continue
                return None
            scores[cid] = score
    else:
        return None
    if not scores or not all(isfinite(x) for x in scores.values()):
        return None
    snapshot = RankedSnapshot(request.method, window.current_open, tuple(sorted(scores.items())))
    ranked = tuple(sorted(scores, key=lambda cid: (-scores[cid], cid)))
    weak, weights, risk_off = (), (), False
    if request.regime in ("BREADTH_RECOVERY", "BREADTH_DETERIORATION"):
        from .breadth_transition import breadth_transition
        if request.family != MACRO or len(dates) < 201 or request.membership_known_at > dates[-2]:
            return None
        change = breadth_transition(tuple(closes.values()))
        if change is None or change.signal != request.regime:
            return None
        risk_off = change.signal == "BREADTH_DETERIORATION"
        if risk_off:
            ranked = ()
    elif request.regime:
        if request.regime not in REGIME_METHODS or request.family == WEAK:
            return None
        minimum = 253 if request.regime == "DUAL_CASH_12_1" else 200
        if (len(dates) < minimum + (request.family == MACRO)
                or request.regime == "MARKET_TREND_200" and benchmark is None
                or request.regime == "DUAL_CASH_12_1" and cash is None):
            return None
        def eligible(cid, previous=False):
            end = -1 if previous else None
            return allow_regime(request.regime, closes=closes[cid][:end],
                                benchmark_closes=benchmark[:end] if benchmark is not None else None,
                                cash_closes=cash[:end] if cash is not None else None,
                                universe_closes=[series[:end] for series in closes.values()])
        current = tuple(cid for cid in ranked if eligible(cid))
        if request.family == MACRO and (request.membership_known_at > dates[-2] or current == tuple(cid for cid in ranked if eligible(cid, True))):
            return None
        ranked, risk_off = current, not current
    elif request.family == MACRO:
        return None
    if request.leadership:
        if not isinstance(request.previous_ranks, RankedSnapshot) or request.membership_known_at > request.previous_ranks.observed:
            return None
        if request.leadership not in ("NEW_LEADER","PERSISTENT_LEADER","RANK_IMPROVEMENT","RANK_DETERIORATION","LEADER_EXIT"):
            return None
        if (request.leadership in ("RANK_DETERIORATION", "LEADER_EXIT")) != (request.family == WEAK):
            return None
        try:
            changes = leadership_changes(request.previous_ranks, snapshot, as_of=as_of)
        except (ValueError,TypeError):
            return None
        qualifying = {item.con_id for item in changes if request.leadership in item.signals}
        ranked = tuple(cid for cid in ranked if cid in qualifying)
    if request.group:
        if request.family == WEAK or request.leadership or request.regime:
            return None
        if request.group in ETF_PROXY_METHODS:
            picks = proxy_rotation(request.group, scores, request.proxies, as_of=window.previous_close,
                                   top_groups=request.top_groups)
        else:
            picks = group_rotation(request.group, scores, request.classifications, as_of=window.previous_close,
                               top_groups=request.top_groups, names_per_group=request.names_per_group,
                               industries_per_sector=request.industries_per_sector,
                               min_members=request.minimum_group_members)
        if not picks:
            return None
        ranked = tuple(item.con_id for item in picks)
        weights = tuple((item.con_id,item.target_weight) for item in picks)
    if not ranked and not risk_off:
        return None
    if request.family == WEAK:
        weak = tuple(reversed(ranked))[:request.target_count]
        if not weak:
            return None
    return RotationSelection(request.family, request.method, window.current_open, window.opening_end,
                             snapshot, ranked, request.target_count, weak, weights, risk_off)


def execute_rotation(selection, book, quotes, *, as_of, exit_rank=None, **controls):
    """Apply a selection in a research portfolio. Weak signals only reduce existing positions."""
    if not isinstance(selection, RotationSelection) or not isinstance(book, RotationBook):
        raise ValueError("measured selection and prior synthetic book required")
    if selection.weak:
        weak = set(selection.weak)
        sleeve = replace(book, holdings=tuple((cid,qty) for cid,qty in book.holdings if cid in weak))
        result = rebalance_rotation(sleeve, (), quotes, ranked_at=selection.ranked_at, as_of=as_of,
                                    target_count=1, exit_rank=1, valid_until=selection.valid_until, **controls)
        holdings = tuple(sorted(tuple((cid,n) for cid,n in book.holdings if cid not in weak)+result.book.holdings))
        return replace(result, book=replace(result.book, holdings=holdings))
    count = len(selection.weights) if selection.weights else selection.target_count
    if selection.weights:
        controls["target_weights"] = dict(selection.weights)
    return rebalance_rotation(book, selection.ranked, quotes, ranked_at=selection.ranked_at, as_of=as_of,
                              target_count=count, exit_rank=count if exit_rank is None else exit_rank,
                              valid_until=selection.valid_until, **controls)
