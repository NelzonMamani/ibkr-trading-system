"""Optional walk-forward regime selection on paired, realized, net sleeve returns.

Inputs come from the research producer. Costs include both legs of a completed
holding window. Cases and controls have equal elapsed horizons. Each pair uses
a different calendar year so confidence is never based on daily sample counts.
"""
from dataclasses import dataclass
from datetime import datetime
from math import comb, isfinite
from statistics import fmean


@dataclass(frozen=True)
class SleeveWindow:
    start: datetime
    end: datetime
    state: str
    state_known_at: datetime
    returns_known_at: datetime
    # (Pxx, gross simple return, fractional round-trip cost) for each sleeve.
    outcomes: tuple
    benchmark_return: float


@dataclass(frozen=True)
class ConditionalStudy:
    model_id: str
    benchmark_id: str
    universe: tuple
    registered_at: datetime
    holdout_start: datetime
    trials: int
    # Ordered (regime window, matched other-state control), training then holdout.
    pairs: tuple


def _aware(t):
    return isinstance(t, datetime) and t.utcoffset() is not None


def _number(x):
    return type(x) in (float, int) and isfinite(x)


def _net(window, members, as_of):
    if (not isinstance(window, SleeveWindow) or not all(_aware(t) for t in
            (window.start, window.end, window.state_known_at, window.returns_known_at))
            or not window.state_known_at <= window.start < window.end <= window.returns_known_at < as_of
            or not isinstance(window.state, str) or not window.state
            or not _number(window.benchmark_return) or window.benchmark_return < -1):
        raise ValueError
    nets = {}
    for sleeve, gross, cost in window.outcomes:
        if (sleeve in nets or sleeve not in members or not _number(gross)
                or not _number(cost) or gross < -1 or cost < 0 or gross-cost < -1):
            raise ValueError
        nets[sleeve] = gross-cost
    if nets.keys() != members:
        raise ValueError
    return nets


def eligible_sleeves(study, *, state, as_of, universe, strict=False):
    """Return qualified sleeve IDs. Invalid/incomplete evidence qualifies none."""
    def unavailable():
        if strict:
            raise ValueError("unavailable conditional sleeve evidence")
        return frozenset()
    try:
        members = frozenset(universe)
        if (not isinstance(study, ConditionalStudy) or not _aware(as_of)
                or not _aware(study.registered_at) or not _aware(study.holdout_start)
                or not study.registered_at < study.holdout_start < as_of
                or not isinstance(study.model_id, str) or not study.model_id.strip()
                or not isinstance(study.benchmark_id, str) or not study.benchmark_id.strip()
                or len(members) != len(study.universe) or members != set(study.universe)
                or not members or not members <= {f'P{i:02}' for i in range(1,20)}
                or type(study.trials) is not int or study.trials < len(members)):
            return unavailable()
        samples = {m: ([], []) for m in members}
        last_year = 0
        for case, control in study.pairs:
            case_net, control_net = _net(case, members, as_of), _net(control, members, as_of)
            year = case.start.year
            if (case.state != state or control.state == state or year <= last_year
                    or any(t.year != year for t in (case.end,control.start,control.end))
                    or case.end-case.start != control.end-control.start
                    or min(case.end,control.end) > max(case.start,control.start)):
                return unavailable()
            last_year = year
            is_holdout = min(case.start, control.start) >= study.holdout_start
            if not is_holdout and max(case.returns_known_at,control.returns_known_at) > study.registered_at:
                return unavailable()
            for m in members:
                excess = case_net[m]-case.benchmark_return
                relative = excess-(control_net[m]-control.benchmark_return)
                samples[m][int(is_holdout)].append((case_net[m], excess, relative))
        if any(len(train) < 3 or len(test) < 6 for train, test in samples.values()):
            return unavailable()
        accepted = set()
        for m, (train, test) in samples.items():
            if any(fmean(metric) <= 0 for sample in (train, test) for metric in zip(*sample)):
                continue
            signs = [relative > 0 for _,_,relative in test if relative != 0]
            n, wins = len(signs), sum(signs)
            if study.trials * sum(comb(n,k) for k in range(wins,n+1)) / 2**n <= .05:
                accepted.add(m)
        return frozenset(accepted)
    except (ValueError,TypeError,AttributeError,OverflowError):
        return unavailable()
