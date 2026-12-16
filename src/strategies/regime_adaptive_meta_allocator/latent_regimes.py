"""Forward-filtered volatility states and directional CUSUM on daily benchmark returns."""
from dataclasses import dataclass
from datetime import datetime
from math import exp, isfinite, log, log1p

from src.market_data.session_pct_change import covered_opening_window
from src.strategies.common.intraday_replay import covered_replay_close_sessions

METHODS = frozenset({"HMM_CALM_POSTERIOR", "HMM_STRESS_POSTERIOR",
                     "CUSUM_UPSHIFT", "CUSUM_DOWNSHIFT"})


@dataclass(frozen=True)
class LatentClose:
    con_id: int
    at: datetime
    known_at: datetime
    adjusted_close: float


@dataclass(frozen=True)
class LatentReceipt:
    """Parameters in daily log-return units, fixed before this history begins."""
    con_id: int
    source: str
    declared_at: datetime
    closes: tuple[LatentClose, ...]
    calm_sigma: float = .008
    stress_sigma: float = .025
    calm_stay: float = .95
    stress_stay: float = .85
    baseline_mean: float = 0


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _number(value):
    return type(value) in (float, int) and abs(value) <= 1e100 and isfinite(value)


def _returns(receipt, as_of):
    if (not isinstance(receipt, LatentReceipt) or not _aware(as_of) or not _aware(receipt.declared_at)
            or type(receipt.con_id) is not int or receipt.con_id <= 0
            or not isinstance(receipt.source, str) or not receipt.source.strip()
            or type(receipt.closes) is not tuple
            or not all(_number(v) for v in (receipt.calm_sigma, receipt.stress_sigma, receipt.calm_stay,
                                            receipt.stress_stay, receipt.baseline_mean))
            or not .00001 <= receipt.calm_sigma < receipt.stress_sigma <= 1
            or not 0 < receipt.calm_stay < 1 or not 0 < receipt.stress_stay < 1
            or abs(receipt.baseline_mean) >= 1):
        return ()
    known = []
    for row in receipt.closes:
        if not isinstance(row, LatentClose) or not _aware(row.known_at):
            return ()
        if row.known_at > as_of:
            continue
        if (type(row.con_id) is not int or row.con_id != receipt.con_id
                or not _aware(row.at) or row.at > row.known_at
                or not _number(row.adjusted_close) or row.adjusted_close <= 0):
            return ()
        known.append(row)
    if len(known) < 21 or receipt.declared_at > known[0].at:
        return ()
    window = covered_opening_window(as_of)
    if (window is None or known[-1].at != window.previous_close
            or not covered_replay_close_sessions(tuple(row.at for row in known))):
        return ()
    return tuple(log(b.adjusted_close)-log(a.adjusted_close) for a,b in zip(known,known[1:]))


def _log_add(left, right):
    return max(left, right) + log1p(exp(-abs(left - right)))


def _stress_probability(returns, model):
    log_calm_stay = log(model.calm_stay)
    log_stress_stay = log(model.stress_stay)
    log_calm_to_stress = log1p(-model.calm_stay)
    log_stress_to_calm = log1p(-model.stress_stay)
    log_switch_sum = _log_add(log_calm_to_stress, log_stress_to_calm)
    log_calm = log_stress_to_calm - log_switch_sum
    log_stress = log_calm_to_stress - log_switch_sum

    # Keep both states in log space so a rounded posterior cannot erase a state.
    for observation in returns:
        calm_prior = _log_add(log_calm + log_calm_stay, log_stress + log_stress_to_calm)
        stress_prior = _log_add(log_stress + log_stress_stay, log_calm + log_calm_to_stress)
        centered = observation-model.baseline_mean
        log_odds = (stress_prior - calm_prior + log(model.calm_sigma/model.stress_sigma)
                    + .5*((centered/model.calm_sigma)**2-(centered/model.stress_sigma)**2))
        normalizer = log1p(exp(-abs(log_odds)))
        log_calm = min(0.0, -log_odds) - normalizer
        log_stress = min(0.0, log_odds) - normalizer
    return exp(log_stress)


def _last_cusum(returns, model):
    positive = negative = 0.
    event = None
    for value in returns:
        z = (value-model.baseline_mean)/model.calm_sigma
        positive = max(0.,positive+z-.5)
        negative = min(0.,negative+z+.5)
        event = None
        if positive >= 5:
            event = "RISK_ON"
        elif negative <= -5:
            event = "RISK_OFF"
        if event:
            positive = negative = 0.
    return event


def classify(method, receipt, *, as_of):
    if not isinstance(method,str) or method not in METHODS:
        return None
    returns = _returns(receipt, as_of)
    if not returns:
        return None
    if method.startswith("HMM_"):
        stress = _stress_probability(returns, receipt)
        if method == "HMM_CALM_POSTERIOR" and stress <= .20:
            return "RISK_ON"
        if method == "HMM_STRESS_POSTERIOR" and stress >= .80:
            return "RISK_OFF"
        return None
    signal = _last_cusum(returns, receipt)
    expected = "RISK_ON" if method == "CUSUM_UPSHIFT" else "RISK_OFF"
    return expected if signal == expected else None
