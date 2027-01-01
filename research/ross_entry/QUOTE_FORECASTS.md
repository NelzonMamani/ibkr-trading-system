# Delayed quotes and optional target review

These tools evaluate historical observations. They have no broker, scanner or order interface. They do not change the entry limit, stop, target or cash budget used by an existing strategy.

## Inputs

Use one contract and continuous session phase per tape. Sort by receipt time before calling any function. Prices are integer cents, sizes are displayed shares and both clocks are UTC microseconds. Each row has ten fields in this order.

```python
[receipt, source, stream, subscription, bid, ask, bid_size, ask_size, valid, metadata]
```

Construct signals from decision prefixes. Construct labels in a separate pass over complete tapes. Keep missing labels as missing and record how often they occur. A subsequent quote can be unavailable even if a decision has a valid prefix.

## Price forecasts

```python
from research.ross_entry import bid_probability as probability
from research.ross_entry import quote_ranges as ranges
from research.ross_entry.bid_floor import estimate_bid_floor


def train(cutoff, observations):
    # cutoff is a UTC calendar date. observations contains previous sessions.
    pairs, records = [], []
    for contract, tape, at in observations:
        x = probability.signal(tape, at)
        if x is not None:
            pairs.append((x, probability.label(tape, x)))
        state = ranges.context(tape, at)
        if state is not None:
            records.append((contract, state, ranges.observe(tape, state)))
    return probability.BidRisk(cutoff, pairs), ranges.Ranges(cutoff, records)


def forecast(models, prefix, at, sampled_bids):
    risk, intervals = models
    x = probability.signal(prefix, at)
    state = ranges.context(prefix, at)
    p_down = risk.estimate(x) if x is not None else None
    band = intervals.estimate(state) if state is not None else None
    floor = None
    if state is not None and sampled_bids and sampled_bids[-1] == state.bid:
        floor = estimate_bid_floor(sampled_bids, state.ask - state.bid)
    return p_down, band, floor
```

- The bid model predicts a decline on the first supported quote at least 500 ms later on both clocks. Training requires at least 500 eligible observations, both outcomes and the optional scikit-learn package. The model abstains when history is insufficient. Score against the prior decline frequency using Brier loss.
- The range model uses earlier days only, spacing decisions by 20 seconds per contract before checking label availability. It requires 30 observations from three contracts per spread and recent range group. Compare to the pooled estimate on identical cases with `pooled=True`.
- The three prices describe the median delayed ask, the lower decile of the sampled minimum bid and the upper quartile of the sampled maximum bid. The extrema use ten delayed samples after the purchase observation. They do not identify which price came first. Score each quantile separately. `band.net_at_high(shares, extra)` returns a cost scenario in hundredths of a cent with extra cents per side. It does not estimate expected return.
- The downside estimate uses up to 13 bid samples at half-second intervals, including the current bid. Reset across gaps and changes of instrument or feed. A lower estimate is a scenario for testing risk. It does not guarantee a sale at that price.

## Review a discretionary target

Call `target_projection.review_target` only on an ordinary target decision after higher-priority protections have been checked. Supply the tape starting at the purchase, the entry and target receipt times, the exclusive session end, the cost-adjusted purchase price, the stop, the target, shares and additional sale slippage.

A pullback followed by higher lows and a renewed bid advance can qualify for up to 30 more seconds, subject to a 60-second overall limit. The target estimate is capped at two additional units of initial risk. A sustained retreat of one risk unit for six seconds, loss of depth, a protective price, or a deadline can end the extension sooner.

Evaluate a control with an unreachable projected price as well. If the same exits occur, the observed gain comes from the holding rule and offers no evidence that the projected level is accurate.

A missing projection retains the original decision. A projection with a missing trigger is unresolved. A trigger time still needs a separate sale simulation with latency, fees, adverse prices and depth checks. Compare simultaneous trades in a shared account because one longer hold can displace later entries.

## Checks

Run `python -m unittest discover -s tests -p 'test_ross_*.py'` from the repository root in a research checkout. The optional model fitting test skips when scikit-learn is absent. Use fresh sessions and symbol exclusions to evaluate transfer before considering strategy changes.
