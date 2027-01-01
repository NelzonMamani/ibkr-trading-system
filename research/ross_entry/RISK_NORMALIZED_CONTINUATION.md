# Risk-normalized continuation evidence

This module is an offline/research-only assessor. It cannot authorize an order,
replace an incumbent protective stop, create a broker connection or certify a
fill. It supplements, and does not override, the original partial runner.

## Fixed hypothesis

At a discretionary profit exit, require 30 seconds of receipt-known, continuous
same-contract/session quotes, one-second samples no more than one second old,
a rising median and non-decreasing low, at least two upward samples, current
bid at least two entry-to-stop distances above the modeled paid price, current
spread no more than four cents and four percent of the bid, displayed size on
both sides at least ten times quantity, at least one-quarter bid-side depth,
and strictly positive cost-aware liquidation mark of at least ten cents.
A recovered intermediate lock may last at most 10 ms; neither a locked sample
nor a later quote can be used as a decision price.

Split a qualifying multi-share position by rounding half upward. Only after an
independently verified actual first sale, compute an aggregate cost-aware floor
and ratchet the runner by the greater of three initial price risks and twice
observed median nonzero quote movement (minimum two cents). Keep the original
stop, the paid price and the positive modeled combined floor. Exit observations
are not fills; the caller must prove continuity, delayed source and receipt,
quantity and cancellation/stop handling. Limit participation to 150 seconds,
or 60 seconds without a new peak. No future price is used in assessment.

## Scope and validation

The fixed comparison was made against the prior chronological selected research
schedule from the same stored data, six combinations of entry delay (500/501 ms)
and modeled ordinary/additional adverse costs (0/1/2 cents each side). Exit delay
remained 500 ms. All incumbent selected positive outcomes and archived controls
were retained, without unpriced exits in those six comparisons. One additional
partial runner improved the three 500 ms cases on a later recorded stock-day
and the other three cases were unchanged. The short-window competing rule failed
shared-position occupancy checks and was rejected. This is not independent
forward-session validation or evidence of live profitability. Capital risk and
order permission remain unchanged. Broader earlier entry and renewed re-entry
experiments did not pass the same preservation/profit tests.

The module accepts an independently modeled liquidation mark and aggregate
net-floor calculator; those must include costs, sizes and actual first-sale
evidence. The helper does not itself execute the account replay. Synthetic tests
cover input clocks, stale/gapped books, temporary locked quotes, spread/depth,
risk cushion, odd split, aggregate floor, ratchet, timeout and no order permission.
