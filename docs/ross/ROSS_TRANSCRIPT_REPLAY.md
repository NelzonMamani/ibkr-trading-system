# P01 transcript experiments • 22 December 2026

Research only. Read the per-event ross_tests.jsonl output of observation_windows.
Older V5 archives without a focus journal cannot reconstruct these intrabar paths.
Compare identical entry IDs. Exclude incomplete coverage from return rankings.
Do not infer broker fills, live authority or a profitable policy from these cases.

## Stock selection

[Day 1](https://www.youtube.com/watch?v=su9N4hqxffM&t=363s) and
[Max Loss](https://www.youtube.com/watch?v=MG-ZMqnTsRc&t=415s) motivate
ross_preferences.four_of_five. A ranked name has to pass the four measurable
pillars and the separate volume check. A completed empty query is evidence
about one provider request only. Unqualified headlines and lost evidence
remain distinct. No exception changes the selection gate. A veto stands.

## Setup recognition

[SEAT](https://www.youtube.com/watch?v=16_CMyw5ncE&t=176s) motivates
testing retained impulse. E2_PULLBACK_STUDY separates the first five-second
TRADES evidence from the subsequent ten-second outcome. A confirmed higher
low followed by expansion is required to measure structural retention.
Record the 1m and 5m measurements separately. An anchor that is absent or
ambiguous cannot authorize a reset. These rows never count as real triggers.

## Active trade management

[Class](https://www.youtube.com/watch?v=3E42v7Egw_k&t=2510s) and
[FCUV](https://www.youtube.com/watch?v=nsBr1f_zSxs&t=735s) motivate
competing hypotheses. On the same protected focus entry compare:

- candle_exit_study exits at a red ten-second close or an upper wick
  comprising at least half the range.
- red_volume_study retains the wick signal but tests red volume against
  1.2 times the largest green volume in the prior six full ten-second
  post-entry slots. A red first half may already reach the full threshold.
  No volume projection. A missing reference cannot prove light pressure.
  Bar colour cannot establish sell-initiated volume. Depth is unavailable.
- Both keep original protective priority and require a subsequent valid bid.
  The five-second test is the earliest available aggregate, not a tick exit.
  Candle studies have no automatic 2R or 120s liquidation. Neither changes
  FIXED_2R, BREAKEVEN_2R or TRAIL_1R. candle_pair_complete is a conservative
  coverage filter. Check gaps and unknowns before comparing gross R.
  The lookback and numerical thresholds are research choices. Validate
  later unseen sessions, include costs and report censored trades separately.

[VTIX](https://www.youtube.com/watch?v=83Yuliq1vHA&t=372s) motivates
observation_scaling.scaling_study. Use integer cents. A 4,000-share add
at an inferred 400 to 4,000 at 350 implies a 375 average. Model PENDING,
CANCELLED and ACK separately. Old-level risk assumes every share can exit
there. Pending stress assumes only the original shares exit there and
the uncovered shares lose all value. This is a stress scenario, not a
predicted loss. After a trim verify protection quantity independently.
No actual fill or replacement timing is inferred. One share cannot be trimmed.

## Eight priorities and remaining evidence

1. Float corroboration still needs fresh independent provider captures.
2. Verify share units and longer RVOL history against actual sessions.
3. Empty news is now identifiable. Issuer and sector qualification remain open.
4. Five-second evidence is bounded. Tick timing remains unknown.
5. Fresh structural evidence is measured. Validate ABCD resets separately.
6. Compare real focus triggers with executable bids on complete captures.
7. Cancellation and error tests cover simulated interruptions. Broker restart,
   partial fills and cancel/replace races still require separate proof.
8. Supervised PAPER is pending explicit authorization. PAPER_READY and LIVE_READY remain NO.

## Comparing decisions under the same conditions

These paths describe analysis of recordings, never order routing.

```mermaid
flowchart TD
    A[Calibrated volume and corroborated float] --> B{Same feed and phase?}
    B -->|Yes| C[Measure rotation per second]
    B -->|No| D[Reset baseline]
    E[First five seconds of trades] --> F{Order of extremes known?}
    F -->|No| G[Record ambiguity]
    F -->|Yes| H[Track break and reversal]
    C --> I[Research context]
    H --> I
    J[Existing confirmed setup and fresh quote] --> K[Protected one-share simulation]
    K --> L[Fixed 2R, breakeven, trail]
    K --> M[Red close or rejection]
    K --> N[Heavy red volume or rejection]
    L --> O{Same entry and complete paths?}
    M --> O
    N --> O
    O -->|Yes| P[Compare return, duration and giveback]
    O -->|No| Q[Keep incomplete records visible]
```

1. E1_SELECTION. Rotation velocity divides the change in cumulative shares
   by verified float and callback elapsed seconds. Study only consecutive
   selected observations. It is a receipt rate, not exchange latency or
   directional buying. The New York session buckets use 09:30 and 16:00,
   so early-close days require separate session review.
2. E2_PULLBACK_STUDY. The FCUV-style reversal label is computed after the
   second five-second segment. A high and low inside the same first segment
   cannot establish trade order. Keep such rows under E2_REVERSAL_STUDY
   without creating an entry. A rebound alone cannot reset an ABCD setup.
3. FOCUS_STREAM_SIM. See engine3_paired_exits.csv. Gross R uses the original
   ask less original protective stop as denominator. Giveback measures peak
   sampled bid less exit bid in R. Adverse R measures the deepest observed
   move below entry. The cost sensitivity subtracts one cent per share from
   the observed result, once. It does not claim to model commissions.
   Positive volume_minus_close_r favours the volume policy on that event.
   Negative extra_hold_seconds means it exited earlier. Candle variants have
   no artificial time cap, unlike the three benchmark experiments. Report
   incomplete counts alongside matched outcomes to expose selection bias.

### Protection after an add

```mermaid
flowchart TD
    A[Additional shares filled] --> B{Replacement status}
    B -->|Pending| C[Flag uncovered increment]
    B -->|Cancelled| D[Stress all shares uncovered]
    B -->|Acknowledged| E[Apply stop slippage and total fees]
    E --> F{Partial sale?}
    F -->|No| G[Estimate net result at stop]
    F -->|Yes| H{Remaining coverage confirmed?}
    H -->|No| I[Flag excess stop shares and withhold net result]
    H -->|Yes| G
```

VTIX illustration with 8,000 shares at a revised $3.75 average. A two-cent
adverse stop fill and $5 total fees turn nominal breakeven into a $165 loss.
Selling 1,000 at $4.50 and confirming protection on 7,000 leaves $605 net
under the same stress. These are assumed scenarios, not reported fills.
No actual stop replacement, sale or simulated broker connection is requested.
