# Ross setup and exit replay audit • 24 December 2026

## Scope

The offline replay used 221 distinct archived windows. 157 contained focus charts.
The chart audit reconstructed completed candles from five-second TRADES receipts,
separated by connection epoch, contract, symbol and request. It used the stored
review clocks, excluded benchmarks and did not arm execution. The offline
collector harness supplied its config and trace adapter. Detector implementations
were checked against the PR source. The replay rejected 431 invalid five-second
receipts and processed 24,507 recorded chart reviews. All 45 unique current-close
trigger IDs agreed with the original stream. No extra trigger IDs were found.

Agreement measures repeatability. Both runs use related detectors. This cannot
establish precision or recall. Missing reference data, disabled detectors,
unmet prerequisites and genuine negative signals all contribute to zero counts.
Detections can repeat across many adjacent reviews. Trigger counts use the
distinct event IDs emitted at the chart close. The micro pullback path also
uses a separate refinement check. No row establishes a broker fill.

## Family ledger

Each canonical implementation received 24,507 registry checks including input
and session blocks. GAP_CONTINUATION is an alias of GAP_GO. The last column is
the most frequent diagnostic, not a complete explanation of every rejection.

|Family|Detected reviews|Unique triggers|Most frequent rejection|
|---|---:|---:|---|
|GAP_GO|0|0|pr4_input_block:ORB_GAP_GO:premarket_high=MISSING|
|ORB|0|0|No reason supplied|
|FIRST_PULLBACK|86|4|missing initial impulse|
|MICRO_PULLBACK|174|3|price below EMA9|
|BULL_FLAG|0|0|no impulse move|
|KEY_LEVEL_BREAK|0|0|missing_price_fields|
|ABCD|3546|14|STRUCTURE_BROKEN_BELOW_A|
|CUP_HANDLE|0|0|invalid_session|
|MOMENTUM_RECLAIM|4745|0|reclaim not confirmed|
|PREMARKET_HIGH_BREAK|0|0|pr4_input_block:PMH_BREAK:premarket_high=MISSING|
|HALT_RESUME|0|0|disabled_no_halt_tape_in_pattern_inputs|
|PARABOLIC_EXHAUSTION|150|0|acceleration_not_increasing|
|GAP_FILL|0|0|gap_fill_missing_prior_close|
|OPENING_DRIVE|0|0|No reason supplied|
|OPENING_FAKEOUT|0|0|not regular session|
|CONSOLIDATION_BREAKOUT|196|16|consolidation too wide|
|FLAT_TOP_BREAKOUT|0|0|liquidity_spread_too_wide|
|ASCENDING_TRIANGLE|0|0|triangle_resistance_not_flat|
|PENNANT|0|0|pennant_missing_measured_impulse|
|RANGE_BREAK|50|0|range_upper_boundary_not_flat|
|HOD_BREAK|0|0|invalid_session|
|EMA_PULLBACK|0|0|invalid_inputs|
|VWAP_PULLBACK|0|0|invalid_inputs|
|THREE_BAR_PULLBACK|1917|6|structural_invalidation_breached|
|TREND_CONTINUATION_STAIR_STEP|0|0|invalid_inputs|
|SECOND_PULLBACK|348|2|structural_invalidation_breached|
|FAILED_ORB_FAKEOUT|0|0|No reason supplied|

## Interpretation

Momentum reclaim and range break were detected without a qualifying trigger.
Parabolic exhaustion is a risk signal. Halt/resume requires an authoritative
halt tape. Do not infer a halt from a gap in the feed. Chart-only evaluation
lacked validated premarket-high references, prior-close context and some
liquidity inputs. Some histories included previous closes but their existence
alone is insufficient to establish decision-time linkage. Do not turn missing
inputs into positive examples.

The flat-chart test covers all 28 names. Targeted controlled formations cover
range, triangle and pennant with a missing-bar negative control. Gap & Go, its
alias and premarket-high break are checked with supplied levels and a wide
spread rejection. EMA, VWAP and stair-step continuation are exercised with
controlled liquidity and a missing-liquidity rejection. These are detector
tests, not evidence that a real quote, signal or order would be available.

## Running the research controls

Use the existing offline market_replay command with non-overlapping sealed
recordings from one session and a verified previous session. The report now
includes detector_checks by pattern ID, plus research_audit on each replay
signal. Only the original entry path is used to compare exit variants.
Alternative quote times are reported separately. A candidate book classified
READY is not a verified handoff. Unmatched exits are excluded from paired
comparisons. No historical result creates trading permission.

The separate Top 5 comparison reproduced 433 paired quote paths and 23,382
original policy outputs (18 controls, three horizons). Only 82 entries allowed
the full comparison, 79 from one day. All 18 controls remained negative in that
sample after conservative target repricing. The 30-second adaptive trail lost
413 cents across the 82 probes. With two receipts below the reference bid it
lost 399 cents. With a one-second confirmation it lost 403 cents. These gross
one-share equivalents exclude costs. The reference bid is a proxy in these
probes. A confirmed setup uses its own trigger. No policy promotion is supported.

## Release boundary

The scanner continuity fix checks for an attached research journal before
evaluating the PAPER-only branch. Existing read-only continuity tests are
unchanged. Defaults, broker permissions, strategy selection and order limits
are unchanged. Require independent chart labels, additional sessions and
verified supervised receipts before claiming operational reliability.

