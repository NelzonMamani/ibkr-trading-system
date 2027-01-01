"""Evidence for momentum recovery after an observed quote interruption.

This is an offline attention mechanism. It never permits an order, infers a
fill, or updates stock selection, capital or exit policy. Quote and trade
rows follow the normalized entry study schema. Prices are integer cents;
timestamps are received/source UTC microseconds. The caller scopes both
streams to one date, contract and recording epoch. Counter continuity requires
raw invalid/reset observations to be retained (observer._channels with
retain_counter_faults=True); a filtered positive-trade tape is insufficient.
"""
from bisect import bisect_right
from dataclasses import dataclass, field
from operator import itemgetter
from math import isfinite
from statistics import median

M = 1_000_000
STAMP = itemgetter(0)


@dataclass(frozen=True)
class RecoveryEvidence:
    reset_us: int
    age_seconds: float
    bid: int
    ask: int
    recent_rise: int
    prior_high_difference: int
    volume_rate_ratio: float
    cumulative_shares: int
    recent_volume: int
    prior_volume: int
    spread_compression: float
    median_bid_rise: float
    bid_size_fraction: float
    allows_order: bool = field(default=False, init=False)


def _valid_quote(q):
    return (len(q) >= 9 and q[8] is True and
            all(type(v) is int for v in q[:8]) and
            0 < q[1] <= q[0] <= q[1] + 2*M and
            0 < q[4] < q[5] and min(q[6:8]) > 0)


def _whole_counter(value):
    # Normalized recordings use float(total); accept exact whole shares only.
    return (type(value) is int and value > 0 or
            type(value) is float and isfinite(value) and
            0 < value <= 2**53-1 and value.is_integer())


def _valid_trade(q):
    return (len(q) >= 8 and q[7] is True and
            all(type(q[i]) is int for i in (0, 1, 2)) and
            0 < q[1] <= q[0] <= q[1] + 2*M and _whole_counter(q[5]))


def _ordered_prefix(rows, now_us):
    """Strict receive ordering, restricted to observations available now."""
    prefix = []
    for q in rows:
        if not q or type(q[0]) is not int or q[0] <= 0:
            return None
        if q[0] > now_us:
            break
        if prefix and q[0] < prefix[-1][0]:
            return None
        prefix.append(q)
    return prefix


def most_recent_reset(quotes, *, previous_quote=None):
    """Return the first valid book after the most recent observed interruption.

    A quote gap is an attention reset, not proof of a trading halt. Input must
    be receipt-ordered and from one contract/date/epoch. Never use bars to fill
    an absent book. The first quote alone is not evidence of interruption.
    """
    prior = previous_quote
    reset = None
    broken = False
    for q in quotes:
        if len(q) < 9 or (prior is not None and q[0] < prior[0]):
            return None
        if prior is not None and (q[0]-prior[0] > 2*M or q[2:4]!=prior[2:4]
                                  or q[1]<prior[1] or not _valid_quote(prior)):
            broken = True
        if not _valid_quote(q):
            broken = True
        elif broken:
            reset = q[0]
            broken = False
        prior = q
    return None if broken else reset


def evidence(quotes, trades, *, now_us, previous_quote=None):
    """Return causal recovery evidence, or None if coverage is insufficient.

    Sample five preceding one-second books and the current book. Require four
    distinct source timestamps, rising bids, same subscription, and two
    positive disjoint cumulative-share changes after the reset, with a rate
    normalized by actual source intervals around the four-second cutoffs.
    A volume-rate ratio is not trade direction or a continuation forecast.
    """
    if type(now_us) is not int or now_us <= 0:
        return None
    q = _ordered_prefix(quotes, now_us)
    tr = _ordered_prefix(trades, now_us)
    if not q or not tr or any(len(x)<9 for x in q):
        return None
    if previous_quote is not None and (len(previous_quote)<9 or previous_quote[0] >= q[0][0]):
        return None
    reset = most_recent_reset(q, previous_quote=previous_quote)
    if reset is None or not 8*M <= now_us-reset <= 90*M:
        return None
    z = q[-1]
    if (not _valid_quote(z) or not 100 <= z[4] < z[5] <= 2000 or
        min(z[6:8])<20 or z[5]-z[4]>8 or 40*(z[5]-z[4])>z[4] or
        now_us-z[0]>M//2 or now_us-z[1]>2*M or
        (len(q)>1 and q[-2][0]==z[0])):
        return None
    prior = []
    for t in range(now_us-5*M, now_us, M):
        i = bisect_right(q,t,key=STAMP)-1
        if i<0:
            return None
        a = q[i]
        if (not _valid_quote(a) or a[2:4]!=z[2:4] or a[0]<reset or
            t-a[0]>M or (i and q[i-1][0]==a[0])):
            return None
        prior.append(a)
    if len({a[1] for a in prior+[z]})<4:
        return None
    bids = [a[4] for a in prior]
    widths = [a[5]-a[4] for a in prior]
    bid, ask = z[4:6]
    if bid-min(bids)<2 or bid<median(bids[-3:]) or bid<bids[-1]:
        return None
    live=[p for p in tr if _valid_trade(p)]
    obs=[]
    for t in (now_us-8*M, now_us-4*M, now_us):
        i=bisect_right(live,t,key=STAMP)-1
        if i<0:
            return None
        a=live[i]
        if a[0]<reset or a[2]!=z[2] or t-a[0]>2*M:
            return None
        obs.append(a)
    # Validate the raw receipt-known counter interval, not just the valid
    # snapshot candidates. Zero/invalid counters and later invalid observations
    # can invalidate the comparison even when a subsequent counter is higher.
    samples=[p for p in tr if obs[0][0]<=p[0]<=now_us]
    if any(not _valid_trade(p) or p[2]!=z[2] for p in samples):
        return None
    if any(y[1]<x[1] or y[5]<x[5] for x,y in zip(samples,samples[1:])):
        return None
    first, middle, last = (int(p[5]) for p in obs)
    old,recent=middle-first,last-middle
    older_elapsed = obs[1][1] - obs[0][1]
    recent_elapsed = obs[2][1] - obs[1][1]
    if min(old, recent, older_elapsed, recent_elapsed) <= 0:
        return None
    ratio = (recent * older_elapsed) / (old * recent_elapsed)
    return RecoveryEvidence(reset, (now_us-reset)/M, bid,ask,bid-min(bids),bid-max(bids),ratio,last,recent,old,
                            float(median(widths)-(ask-bid)),float(median(bids[-2:])-median(bids[:2])),
                            float(median([a[6]/(a[6]+a[7])for a in prior])))


def attention_candidate(result: RecoveryEvidence | None) -> bool:
    """Conservative attention profile; not order permission.

    Research threshold: a narrow spread, recovered bid, adequate recent
    volume versus the earlier interval, and spread compression. The profile
    must still be evaluated separately from all ordinary selection/risk gates.
    """
    return bool(result is not None and result.ask-result.bid<=2
                and result.recent_rise>=8 and result.volume_rate_ratio>=0.8
                and result.bid_size_fraction>=0.35 and result.spread_compression>=0
                and result.prior_high_difference>=0 and result.median_bid_rise>=0)
