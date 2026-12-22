# P01 tutorial studies • 22 December 2026

These are offline replay comparisons. They do not choose a policy, modify
protective orders, permit additional entries or establish profitability.
Video links point to supplied transcript offsets. Examples are self-reported.
Thresholds and candle boundaries below are research choices unless attributed.

## How to read the results

Run the existing observation_windows module on consecutive MDC archives.
Keep ross_tests.jsonl for provenance. engine3_tutorial_exits.csv contains
five new counterfactual rows per protected focus entry. Never pool them
as five trades. The original five-policy comparison remains unchanged.

```mermaid
flowchart TD
  Q[Bound quote and one confirmed SIM entry] --> S{Original protection hit?}
  S -->|Yes| X[Protective exit at sampled bid]
  S -->|No| F[First full five-second segment]
  F --> A[Failed push or developing rejection]
  F --> B[Prior low or prior green comparison]
  F --> C[Completed ten-second trend]
  C --> D[Three shrinking green bodies]
  A --> V{Fresh bid after signal and intact stream?}
  B --> V
  D --> V
  V -->|Yes| E[Record separate SIM exit]
  V -->|No| U[Withhold or flag incomplete]
```

## Engine 3 • timing and protection

1. FAILED_BREAK. [Micro pullback 17:45](https://www.youtube.com/watch?v=6P25hNn_H00&t=1065s).
   A complete post-entry five-second TRADES segment must show a high strictly
   above the frozen trigger. A close back at or below it within 15 seconds of
   entry is a failed push. No trigger on a touch alone. This is one observable
   proxy, not proof that a day-high attempt failed. The window is not a forced
   liquidation timer. A move during the partially observed entry bar can be missed.
2. LOWER_LOW. [From Zero 1:51:30](https://www.youtube.com/watch?v=UvXnnFPB1TY&t=6690s).
   Compare the developing five-second or completed ten-second low to the
   previous full post-entry ten-second low. Equal lows do not count. Reset
   after an idle bar. A red candle can hold and a green candle can breach.
3. Minute MACD. Record closed 12/26/9 close-based line, signal and histogram
   at entry and tutorial signal. Require 34 contiguous minute bars and 35
   for signal-cross direction. Keep ten-second evidence separate. A positive
   MACD line can still cross below its signal. No inferred intraminute MACD.
4. PREVIOUS_GREEN. Compare actual red volume against the most recent green
   in six complete post-entry ten-second slots. A first half can already exceed
   that full reference. Contrast with the older 1.2 times maximum experiment.
   Do not infer sell-initiated shares. Missing reference is not light selling.
5. DEVELOPING_TAIL. Upper wick divided by full range at least 0.50, evaluated
   first at five seconds then on the completed ten-second bar. Zero range
   cannot qualify. Different from entry warnings normalised by body.
6. progress_seconds records accepted bid observations at 30 and 60 seconds,
   including first favourable time, peak bid and last R. Preserve CENSORED
   when a policy exits early and GAPPED when the path lacks coverage. These
   checkpoints never create a fill. Use the actual receipt clock for decisions.

New tutorial evidence:

- [MACD opportunity window 18:42](https://www.youtube.com/watch?v=2n2Jt0PEPss&t=1122s).
  Thirty minutes describes a possible period of momentum. Use one-minute
  MACD, not a 30-minute candle or a 30-minute forced hold. Re-evaluate a
  second expansion after consolidation.
- [One-minute scalping 48:13](https://www.youtube.com/watch?v=p1W8Mjl4kWs&t=2893s).
  GREEN_SLOWDOWN tests three shrinking positive bodies with increasing closes
  before the first red bar. Three is a proposed parameter. No early projection.
- [Adding to winners 16:56](https://www.youtube.com/watch?v=KzVbXzkoZkA&t=1016s).
  Repeated failures at double tops can favour taking profit at retest. At
  1:24:19 a trim and smaller subsequent add change average cost. Log fill
  quantities first. Never infer that an exit request has filled.
- [Scaling a strategy 08:35](https://www.youtube.com/watch?v=-N1qf9G3k5c&t=515s).
  Larger size can consume liquidity. One-share results cannot be multiplied
  into a reliable large-order estimate. Stress fees and slippage separately.
- [Level 2 22:41](https://www.youtube.com/watch?v=q5DRctM5C-Q&t=1361s).
  Record adjacent bid depth and withdrawal before trusting apparent support.
  Cancellation alone cannot establish intent. No depth is inferred here.
- [Dip trading 42:12](https://www.youtube.com/watch?v=hz7vhSIXXSc&t=2532s).
  His daily peak-profit giveback rule is distinct from any trade stop. Keep
  daily, position and account risk separate. No personal dollar caps imported.

## Engine 2 • one move, multiple views

7. structure_study.groups links labels only for the same contract, trigger
   cents and unique crossing reconstructed from contiguous traded ten-second
   closes. Repeated reviews can join the same key. Preserve unresolved cases.
   The key groups research observations and does not alter existing plan counts.
8. shape_by_timeframe compares two pre-break dips using the last 13 bars
   before the signal. Separate a shallower, shorter second dip at matching
   rims from a failed high challenge with a held base. Retain broken rim,
   lost first low, missing history and mixed evidence. Not a calibrated
   replacement for existing ABCD or cup-and-handle recognition.

- [Avoiding false breakouts 15:48](https://www.youtube.com/watch?v=1FKu4LH0Xss&t=948s).
  Adverse MACD, red volume, earlier traps, repeated tails near resistance
  and long consolidation are contextual warnings. Test a deep VWAP bounce
  separately from chasing a high.
- [Moving averages 26:21](https://www.youtube.com/watch?v=eTUYXkAr6Pc&t=1581s).
  A daily 200-period level can be resistance during a ten-second entry.
  Never substitute the 200-period average of the fast series.

## Engine 1 • evidence at the decision

9. ross_preferences.prior_rth separates prior regular volume under 100k
   from today's liquidity check. corporate_action_mentions lists recent
   issuer-bound IPO and reverse split headlines. Verify effective date, basis
   and float independently. Do not adjust shares from a headline alone.
10. matched_clock_rvol reuses the native market metric verifier. Evidence
    needs same_clock.current and same_clock.history with a common share_basis_id,
    matching subscription for the current tick and 20 validated prior dates.
    Use the same New York market minute, phase and instrument. No substitution
    of daily volume or interpolation. The current authoritative gate is unchanged.
    Existing archives without this supplement cannot supply a ratio.

- [Breaking news 12:21](https://www.youtube.com/watch?v=JMcaRfFThmg&t=741s).
  A headline alone does not establish a price response. Measure first
  participation, first dip and spread at decision time.
- [Extended hours 17:07](https://www.youtube.com/watch?v=PjVivCcM1B0&t=1027s).
  Check news age after the scan. At 53:15 a hotkey issue illustrates why a
  resting offer must be reconciled before replacing it.
- [Small account 44:19](https://www.youtube.com/watch?v=d1CRtDuUARQ&t=2659s).
  QH illustrates how unsuccessful offer attempts can give back an apparent
  gain. Require actual fills. Cheap-stock examples are account specific.
- [Three concepts 05:06](https://www.youtube.com/watch?v=MiNV8UL18J4&t=306s).
  Judge compliance separately from outcome. A controlled loss can follow
  the plan. No revenge entry or averaging down is authorised by a prior loss.

## Eight-priority checkpoint

1. Float still needs independent timely provider coverage.
2. RVOL validation now accepts compatible snapshots. Collect the historical panel.
3. Corporate news mentions remain unqualified until verified.
4. Five-second evidence bounds the timing. Tick timing remains open.
5. Shared-cross research grouping is separate from ABCD reset authority.
6. Validate the alternatives on natural triggers with intact executable quotes.
7. Interrupted SIM exits are tested. Real broker reconciliation remains open.
8. No broker permission. PAPER_READY = NO and LIVE_READY = NO.

### Timing an observed exit

In engine3_tutorial_exits.csv, bar_delivery_s measures the interval from the end of the triggering bar to callback receipt. signal_to_bid_s measures time from that receipt to the subsequent accepted bid. bid_to_snapshot_s measures time from bid receipt to the frozen snapshot. These are replay observations. They exclude broker routing and fills.

For example, a bar ending at second 15 and arriving at 17.25 with the next accepted bid at 18 incurred 2.25 seconds of delivery delay and 0.75 seconds of bid delay. A conflicting repeat before that bid invalidates the candle study. An identical repeat does not create another signal. An interrupted candidate contributes no exit MACD or latency fields. Protective stops retain precedence.

### Entry delay and volume calibration

Use ross_entry_timing.csv for FOCUS_STREAM_SIM rows. The first four durations sum to close_to_snapshot_s. They measure the wait from candle close to review start, the review itself, the wait until the last required bid, ask or trade timestamp callback, and the remaining wait until snapshot. Close to review includes upstream transport and scheduling. A bound book can still fail selection. Invalid books leave timing empty. The report excludes triggers that never produced a focus study row, so it cannot measure overall quote availability or fill latency.

In engine1_selection.csv compare rvol_status against matched_clock_at_least_5x. The latter uses cumulative shares for the same New York minute across 20 verified prior sessions. Blank means unavailable. A matched-clock pass cannot override a daily failure. Use the phase, minute, session count and prior total to investigate disagreements before considering a change in policy.
