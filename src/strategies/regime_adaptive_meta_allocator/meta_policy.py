"""Simulated P20 allocation decisions. Allocating a sleeve never authorizes an order."""
from dataclasses import dataclass
from datetime import datetime
from math import fsum, isfinite
from pathlib import Path

from src.strategies.common.intraday_replay import aware_time
from src.strategy_portfolio.allocation import AllocationConfig, allocate
from . import consensus, latent_regimes, macro_regimes, market_regimes, sleeve_weights
from .conditional_sleeves import ConditionalStudy, eligible_sleeves
from .sleeve_book import SleeveBook, persist_rebalance, rebalance


@dataclass(frozen=True)
class SleevePermission:
    sleeve: str
    valid_from: datetime
    valid_until: datetime
    allowed_states: tuple[str, ...]
    sim_ready: bool
    source: str


@dataclass(frozen=True)
class BookExecution:
    initial: SleeveBook
    marks: tuple
    # File belongs exclusively to this simulated account.
    journal: Path | None = None
    turnover_limit: float = .25
    drift_band: float = .01
    cost_bps: float = 0


@dataclass(frozen=True)
class FixedBenchmark:
    """Predeclared fractions of the regime budget for a shadow-only comparison."""
    capital_usd: float
    fractions: tuple[tuple[str, float], ...]
    fixed_at: datetime


@dataclass(frozen=True)
class BudgetComparison:
    capital_usd: float
    fixed_usd: tuple[tuple[str, float], ...]
    adaptive_usd: tuple[tuple[str, float], ...]
    delta_usd: tuple[tuple[str, float], ...]
    fixed_cash_usd: float
    adaptive_cash_usd: float


@dataclass(frozen=True)
class MetaRequest:
    method: str
    evidence: object
    weighting: str
    permissions: tuple[SleevePermission, ...]
    returns: tuple
    policy_at: datetime
    risk_on_budget: float = 1.
    neutral_budget: float = .5
    risk_off_budget: float = .25
    sleeve_cap: float = .35
    budgets: tuple = ()
    conditional_study: ConditionalStudy | None = None
    execution: BookExecution | None = None
    annual_vol_target: float = .10
    tail_loss_target: float = .015
    exposures: tuple | None = None
    issuer_cap: float | None = None
    pause_drawdown: float | None = None
    resume_drawdown: float = .05
    benchmark: FixedBenchmark | None = None


@dataclass(frozen=True)
class MetaDecision:
    at: datetime
    method: str
    family: str
    state: str
    weighting: str
    weights: tuple
    cash_weight: float
    book: SleeveBook | None = None
    transfers: tuple = ()
    comparison: BudgetComparison | None = None


def _classify(row, now):
    if row.method in consensus.METHODS:
        return consensus.classify(row.method, row.evidence, as_of=now)
    if row.method in market_regimes.METHODS:
        return market_regimes.classify(row.method, row.evidence, as_of=now)
    if row.method in macro_regimes.METHODS:
        return macro_regimes.macro_state(row.method, row.evidence, as_of=now)
    if row.method in latent_regimes.METHODS:
        return latent_regimes.classify(row.method, row.evidence, as_of=now)
    return None


def _fraction(value):
    return type(value) in (float, int) and isfinite(value) and 0 <= value <= 1


def _permissions(rows, state, now):
    seen = set()
    eligible = set()
    for permission in rows:
        if (not isinstance(permission, SleevePermission) or permission.sleeve not in sleeve_weights.SLEEVES
                or permission.sleeve in seen or type(permission.sim_ready) is not bool
                or not isinstance(permission.source,str) or not permission.source.strip()
                or not isinstance(permission.allowed_states,tuple)
                or set(permission.allowed_states)-{'RISK_ON','RISK_OFF','NEUTRAL'}
                or aware_time(permission.valid_from) is None or aware_time(permission.valid_until) is None
                or permission.valid_from >= permission.valid_until):
            raise ValueError('invalid sleeve permission')
        seen.add(permission.sleeve)
        if permission.sim_ready and permission.valid_from <= now < permission.valid_until and state in permission.allowed_states:
            eligible.add(permission.sleeve)
    return seen, eligible


def _compare_budget(row, now, universe, eligible, budget, adaptive):
    """Compare targets before turnover or funding. Ineligible capital stays in cash."""
    benchmark = row.benchmark
    if (not isinstance(benchmark, FixedBenchmark)
            or not isinstance(benchmark.fixed_at, datetime)
            or aware_time(benchmark.fixed_at) is None or benchmark.fixed_at > row.policy_at
            or type(benchmark.capital_usd) not in (int, float)
            or not isfinite(benchmark.capital_usd) or benchmark.capital_usd <= 0
            or type(benchmark.fractions) is not tuple
            or any(type(pair) is not tuple or len(pair) != 2 or type(pair[0]) is not str
                   or not _fraction(pair[1]) for pair in benchmark.fractions)):
        raise ValueError("invalid fixed budget evidence")
    fixed = dict(benchmark.fractions)
    if (len(fixed) != len(benchmark.fractions) or fixed.keys() != universe
            or fsum(fixed.values()) > 1):
        raise ValueError("inconsistent fixed budget universe")
    target = {}
    if eligible and budget and row.weighting != 'CASH_RESERVE':
        names = sorted(eligible)
        # Reuse the same point-in-time panel and controls as the adaptive solver.
        series = sleeve_weights._series(row.returns, names, now)
        if series is None:
            raise ValueError("unavailable comparison history")
        target = sleeve_weights._constrain(
            [fixed[s] for s in names], names, series, budget, row.sleeve_cap,
            row.pause_drawdown, row.resume_drawdown, row.exposures, row.issuer_cap, now, True)

    capital = benchmark.capital_usd

    def dollars(weights):
        allocations = allocate(capital, [
            AllocationConfig(s, weights.get(s, 0.), enabled=s in eligible)
            for s in universe
        ])
        return tuple((item.strategy_id, item.budget_usd) for item in allocations)

    baseline, model = dollars(target), dollars(adaptive)
    deltas = tuple((s, new - old) for (s, old), (_, new) in zip(baseline, model, strict=True))
    return BudgetComparison(capital, baseline, model, deltas,
                            capital - fsum(v for _, v in baseline),
                            capital - fsum(v for _, v in model))


def evaluate_meta(row, now):
    if (not isinstance(row,MetaRequest) or not isinstance(row.policy_at,datetime)
            or aware_time(row.policy_at) is None or row.policy_at >= now
            or row.weighting not in sleeve_weights.METHODS
            or not all(_fraction(p) for p in (row.risk_on_budget,row.neutral_budget,row.risk_off_budget,row.sleeve_cap))
            or not 0 <= row.risk_off_budget <= row.neutral_budget <= row.risk_on_budget <= 1
            or not isinstance(row.permissions,tuple) or not row.permissions):
        return None
    state = _classify(row, now)
    if state not in ('RISK_ON','NEUTRAL','RISK_OFF'):
        return None
    universe, eligible = _permissions(row.permissions,state,now)
    if row.conditional_study is not None:
        if row.conditional_study.model_id != row.method:
            return None
        winners = eligible_sleeves(row.conditional_study,state=state,as_of=now,universe=universe,strict=True)
        eligible &= winners
    vol = row.method in market_regimes.VOLATILITY_METHODS or row.method.startswith('HMM_')
    family = 'SF_MACRO_REGIME_SHIFT'
    if vol and state in ('RISK_ON','RISK_OFF'):
        family = 'SF_LOW_VOLATILITY_REGIME' if state=='RISK_ON' else 'SF_HIGH_VOLATILITY_REGIME'
    budget = {'RISK_ON':row.risk_on_budget, 'NEUTRAL':row.neutral_budget, 'RISK_OFF':row.risk_off_budget}[state]
    if row.method == 'CONSENSUS_DISAGREEMENT':
        budget = 0.
    custom = dict(row.budgets)
    if len(custom) != len(row.budgets):
        return None
    if row.weighting == 'CUSTOM_RISK_BUDGET':
        if custom.keys() != universe or any(not _fraction(x) or x <= 0 for x in custom.values()):
            return None
        remaining = fsum(custom[s] for s in eligible)
        custom = {s:custom[s]/remaining for s in eligible}
    # Without two distinct eligible sleeves, retain the previous book pending a
    # supported allocation. A fully revoked mandate and an explicit cash rule can unwind.
    preserve = len(eligible) == 1 and budget > 0 and row.weighting != 'CASH_RESERVE'
    if preserve and row.execution is None:
        return None
    weights = {} if preserve or not eligible or not budget or row.weighting == 'CASH_RESERVE' else sleeve_weights.sleeve_weights(row.weighting,row.returns,eligible=eligible,as_of=now,
                risk_budget=budget,sleeve_cap=row.sleeve_cap,annual_vol_target=row.annual_vol_target,
                tail_loss_target=row.tail_loss_target,budgets=custom,strict=True,
                exposures=row.exposures,issuer_cap=row.issuer_cap,pause_drawdown=row.pause_drawdown,
                resume_drawdown=row.resume_drawdown)
    comparison = None
    if row.benchmark is not None:
        # A comparison may never write a journal, rebalance or reserve child capital.
        if row.execution is not None:
            return None
        comparison = _compare_budget(row, now, universe, eligible, budget, weights)
    book, moves = None, ()
    if row.execution is not None:
        execution = row.execution
        if not isinstance(execution,BookExecution):
            return None
        marked = {m.sleeve for m in execution.marks}
        # Zero targets include previously held or observed sleeves even after readiness expires.
        target = {s:weights.get(s,0.) for s in marked | set(weights)}
        forced = sorted(s for s in marked if s not in eligible or not budget or row.weighting=='CASH_RESERVE')
        kwargs = dict(as_of=now,turnover_limit=execution.turnover_limit,drift_band=execution.drift_band,
                      sleeve_cap=row.sleeve_cap,cost_bps=execution.cost_bps,forced_exit=forced,retain=sorted(marked & eligible) if preserve else ())
        if execution.journal is None:
            book,moves = rebalance(execution.initial,target,execution.marks,**kwargs)
        else:
            book,moves = persist_rebalance(execution.journal,now.isoformat(),execution.initial,target,
                                           execution.marks,permission_ends={
                                               p.sleeve:p.valid_until for p in row.permissions if p.sleeve in eligible
                                           },**kwargs)
    if preserve and book is not None:
        equity = book.cash + fsum(v for _,v in book.balances)
        weights = {s:v/equity for s,v in book.balances if s in eligible and equity>0}
    return MetaDecision(now,row.method,family,state,row.weighting,tuple(sorted(weights.items())),
                        max(0.,1-fsum(weights.values())),book,moves,comparison)
