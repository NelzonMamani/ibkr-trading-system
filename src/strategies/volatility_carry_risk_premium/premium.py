"""Chronological, horizon-matched P14 opportunity qualification in offline research."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite


@dataclass(frozen=True)
class PremiumObservation:
    symbol: str
    observed_at: datetime
    forecast_end: datetime
    implied_vol: float
    forecast_realized_vol: float
    iv_rank: float

    @property
    def variance_spread(self) -> float:
        return self.implied_vol * self.implied_vol - self.forecast_realized_vol * self.forecast_realized_vol


@dataclass(frozen=True)
class PremiumRules:
    """Example research parameters, expressed in annualized variance units."""

    minimum_variance_spread: float = 0.01
    minimum_spread_change: float = 0.002
    low_iv_rank: float = 0.30
    high_iv_rank: float = 0.70
    max_age: timedelta = timedelta(minutes=5)


def _finite(value):
    return type(value) in (float, int) and isfinite(value)


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _valid(row):
    return (isinstance(row, PremiumObservation) and isinstance(row.symbol, str)
            and bool(row.symbol.strip()) and _aware(row.observed_at) and _aware(row.forecast_end)
            and row.forecast_end > row.observed_at
            and all(_finite(v) for v in (row.implied_vol, row.forecast_realized_vol, row.iv_rank))
            and row.implied_vol > 0 and row.forecast_realized_vol > 0 and 0 <= row.iv_rank <= 1)


def qualifying_families(current: PremiumObservation, *, as_of: datetime,
                        previous: PremiumObservation | None = None,
                        rules: PremiumRules = PremiumRules()) -> tuple[str, ...]:
    """Qualify canonical families using forecasts available then, never future realized returns."""
    if not (_aware(as_of) and _valid(current) and isinstance(rules, PremiumRules)
            and all(_finite(v) for v in (rules.minimum_variance_spread, rules.minimum_spread_change,
                                         rules.low_iv_rank, rules.high_iv_rank))
            and 0 < rules.minimum_variance_spread and 0 < rules.minimum_spread_change
            and 0 <= rules.low_iv_rank < rules.high_iv_rank <= 1
            and isinstance(rules.max_age, timedelta) and rules.max_age > timedelta(0)
            and current.observed_at <= as_of < current.forecast_end
            and as_of - current.observed_at <= rules.max_age
            and isfinite(current.variance_spread)
            and current.variance_spread >= rules.minimum_variance_spread):
        return ()
    result = []
    if current.iv_rank <= rules.low_iv_rank:
        result.append("SF_LOW_VOLATILITY_REGIME")
    if current.iv_rank >= rules.high_iv_rank:
        result.append("SF_HIGH_VOLATILITY_REGIME")
    if previous is not None:
        if not (_valid(previous) and previous.symbol == current.symbol
                and previous.forecast_end == current.forecast_end
                and previous.observed_at < current.observed_at and isfinite(previous.variance_spread)):
            return ()
        if current.implied_vol < previous.implied_vol:
            result.append("SF_VOLATILITY_CONTRACTION")
        delta = current.variance_spread - previous.variance_spread
        if previous.variance_spread > 0 and delta <= -rules.minimum_spread_change:
            result.append("SF_SPREAD_REVERSION")
        if delta >= rules.minimum_spread_change:
            result.append("SF_SPREAD_EXPANSION")
    return tuple(result)
