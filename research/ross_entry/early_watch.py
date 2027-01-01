"""Early momentum attention signal, segregated from order eligibility.
Inputs must be receipt-timestamped snapshots from the *same* subscription.
This module neither authorizes orders nor alters the existing selection rules.
Thresholds are research hypotheses, not validated production parameters.
"""
from dataclasses import dataclass, field
from math import isfinite

@dataclass(frozen=True)
class Observation:
    receipt_us: int
    source_us: int
    stream_id: int
    cumulative_shares: int

@dataclass(frozen=True)
class Attention:
    active: bool
    reason: str
    rate_ratio: float | None = None
    rvol: float | None = None
    allows_order: bool = field(default=False, init=False)


def assess(*, now_us: int, opening_reference_cents: int, avg_daily_volume: float,
           float_shares: int, bid_cents: int, ask_cents: int,
           prior_bid_high_cents: int, quote_received_us: int,
           quote_source_us: int, quote_stream: int, scanner_fresh: bool,
           recent: Observation, ten_seconds_ago: Observation,
           forty_seconds_ago: Observation, minimum_volume: int = 100_000,
           minimum_ratio: float = 1.5, max_spread_cents: int = 2) -> Attention:
    """Alert for relative acceleration, using only known prior observations.

    A rate comparison over the requested 10s/30s windows uses actual source
    timestamp differences, not assumed window lengths. It is not an imbalance
    or a guarantee of continuation.
    Caller must provide the previously verified float, prior close, ADV and
    complete preceding bid-high window, all available before now_us.
    """
    ints = (now_us, opening_reference_cents, float_shares, bid_cents, ask_cents,
            prior_bid_high_cents, quote_received_us, quote_source_us, quote_stream,
            minimum_volume, max_spread_cents)
    if any(type(v) is not int for v in ints) or not 0 < minimum_volume or not 0 < max_spread_cents <= 8:
        return Attention(False, 'INVALID_INPUT')
    if not isinstance(avg_daily_volume, (int, float)) or isinstance(avg_daily_volume, bool) or not isfinite(avg_daily_volume):
        return Attention(False, 'MISSING_BASELINE')
    if not isinstance(minimum_ratio, (int, float)) or isinstance(minimum_ratio, bool) or not isfinite(minimum_ratio) or minimum_ratio < 1:
        return Attention(False, 'INVALID_INPUT')
    if scanner_fresh is not True or not 0 < quote_source_us <= quote_received_us <= now_us or not 0 <= now_us - quote_received_us <= 500_000 or not 0 <= quote_received_us-quote_source_us <= 2_000_000:
        return Attention(False, 'STALE_QUOTE_OR_SCANNER')
    if not (0 < opening_reference_cents and 0 < avg_daily_volume and 0 < float_shares <= 50_000_000):
        return Attention(False, 'MISSING_BASELINE')
    width = ask_cents - bid_cents
    if not (100 <= bid_cents < ask_cents <= 2000 and 0 < width <= max_spread_cents and 40*width <= bid_cents and 10*bid_cents >= 11*opening_reference_cents):
        return Attention(False, 'PRICE_OR_SPREAD')
    if not (0 < prior_bid_high_cents < bid_cents):
        return Attention(False, 'NO_BID_BREAK')
    obs = [forty_seconds_ago, ten_seconds_ago, recent]
    if any(not isinstance(x, Observation) or any(type(v) is not int for v in (x.receipt_us, x.source_us, x.stream_id, x.cumulative_shares)) or x.source_us <= 0 for x in obs):
        return Attention(False, 'INVALID_INPUT')
    if any(x.stream_id != quote_stream or x.cumulative_shares <= 0 or not 0 <= x.receipt_us-x.source_us <= 2_000_000 for x in obs):
        return Attention(False, 'UNSCOPED_VOLUME')
    cuts = [now_us-40_000_000, now_us-10_000_000, now_us]
    if any(not 0 <= cut-x.receipt_us <= 10_000_000 for cut,x in zip(cuts,obs)) or not obs[0].receipt_us < obs[1].receipt_us < obs[2].receipt_us:
        return Attention(False, 'STALE_VOLUME')
    old, new = obs[1].cumulative_shares-obs[0].cumulative_shares, obs[2].cumulative_shares-obs[1].cumulative_shares
    old_elapsed = obs[1].source_us - obs[0].source_us
    new_elapsed = obs[2].source_us - obs[1].source_us
    if min(old, new, old_elapsed, new_elapsed) <= 0:
        return Attention(False, 'RESET_OR_NO_COMPARISON')
    ratio = (new * old_elapsed) / (old * new_elapsed)
    rvol = recent.cumulative_shares / avg_daily_volume
    if recent.cumulative_shares < minimum_volume or ratio < minimum_ratio or rvol < 2:
        return Attention(False, 'NO_ACCELERATION',ratio,rvol)
    return Attention(True, 'EARLY_MOMENTUM_WATCH',ratio,rvol)
