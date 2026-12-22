# Ross P01 evidence replay • 22 December 2026

## Scope and reproduction

Use the previous completed US session in YYYYMMDD and pass each MDC V6 ZIP once. From the project root run `python -m tools.ross.replay_mdc_evidence 20261221 <archive.zip> [more archives]`. Output is one JSON object per archive. Inputs remain unchanged. No broker connection, credentials, orders or promotion to verified selection evidence. Run `python -m unittest discover -s tests -p test_ross_mdc_evidence_replay.py` for synthetic regression cases.

The 20 archives from 11:30 to 16:30 London are quarter-hour windows of a single day. Findings below are in-sample diagnostics. An archive boundary can censor a trigger or exit. Use observation_windows.replay_windows for cross-window position continuity. Never infer a flat position from missing quotes.

## Selection and calibration

- Compare a complete set of 12 five-second TRADES bars on one subscription to a later historical one-minute TRADES bar. Exact repeats do not add shares. Gaps, conflicting duplicates, mixed subscriptions and nonpositive references cannot establish scale. 1,004 matched minute sums agreed exactly. 346 other comparisons were unusable. These requests share an IBKR source.
- Compare cumulative tick 8 changes within the same subscription against historical minutes. Take the latest callback at or before each boundary within two seconds. Exclude opening resets. These are receipt-clock comparisons. The median raw delta divided by historical volume was 1.052 across 67 premarket observations and 1.122 across 464 regular-session observations. None matched exactly. Timing, trade filters and feed definitions could all contribute. Do not fit a multiplier or certify tick 8 from these data.
- Compute a separate research ratio using continuous closed regular-session minutes since 09:30 New York divided by mean full-day RTH volume for the last 20 completed daily bars in the receipt. Require the specified previous session. Exclude premarket, the open minute in progress and today's partial daily volume from the baseline. Preserve fractional history and report dates for calendar review. Use the earliest available pair per contract and cutoff within the archive. The inputs are available only after both history responses end. No retroactive entries.
- 44 points across 13 contracts met the RTH reconstruction checks. PMAX after 15 minutes had 16,771,289 shares over ADV20 of 196,781.60, approximately 85.23x. This is not a matched-time ratio. A verified live numerator still requires independent comparison and the existing calibration gate.

## Recognition and handoff

Use the most recent completed ten-second volume divided by the mean of the prior five consecutive slots. Received idle intervals count as zero. Missing intervals break continuity. Skip boundaries including a conservative 13:00 New York early-close guard. Flag a red close above the largest green volume only if at least one green interval exists. The measure is informational and does not trigger sales. Replaying the raw feed reproduced 6,712 ten-second closes with 6,386 ratios and 696 red-volume flags.

Preserve the original ten-second expiry and connection, trade, price and selection checks. Record specific waiting reasons and the furthest admission stage. Replay with one-second snapshots first, then add timestamped callback updates using the prior known subscription. On the same 13 natural events, eight versus nine reached a price above the trigger with an intact stop but incomplete selection sample. WYY gained a price observation at 14:03:08.122 UK. Neither path produced a complete handoff. This comparison is offline and cannot demonstrate callbacks that the running collector did not record.

## Active management

Expose initial risk, gross realised R, loss beyond the original stop and coverage issues in the generated management CSV. A blocked entry, missing exit or inconsistent result does not receive a return. The offline replay examines the first adverse bid callback on the same stream after entry using only previously armed stops. It does not replace the sampled exit price. For 146 entered direct experiments, 78 showed an adverse callback and 41 showed one more than a second before the sampled exit. A warning is not a fill. For WYY the first such bid was $11.60 against an $11.77 stop, 2.029 seconds before the sampled $10.90 exit. No savings or profitability are inferred.

Keep PAPER_READY and LIVE_READY at NO. Verify using a new read-only run with independent TWS comparison, then repeat across sessions before considering any execution change.


## Combined local implementation and validation

The builder now journals timestamped quote callbacks and sizes on the same subscription used for snapshots. It drains a bounded buffer outside the callback path, reports overflow and closes the segment before analysis. A dropped event prevents a complete event replay. The private ZIP gains decision_evidence.json before the CRC check and final rename. Check its status and execution_allowed separately from the original collector status. A failed review must read INCOMPLETE. The engine3_management.csv exit_review column describes sampled risk, while decision_evidence.json records independent callback matching and earlier adverse bid warnings.

Front-load the existing minute history requests for newly selected leaders while preserving the prior queue, request count and three-second pacing. Historical data cannot be backdated into a signal. Across 401 missing-minute blocks, 351 came within the first 120 seconds observed for a stream in its archive. Only 16 had a completed positive previous minute available from that archive before the bar closed. A window can start mid-subscription. The new request order needs a subsequent capture to measure improvement.

Quote callback replay tracks the first aligned price observation above each breakout and then only same-stream bids for up to 120 seconds or the available recording. Store spread, extension, distance to stop, maximum bid interval and first observed boundary. The nine price-ready events had no recorded bid crossing either boundary in the available paths. This is censored evidence. All nine lacked complete entry evidence. Across 45 sampled losses beyond 1R, 35 exit bid prices matched a same-stream callback in the same millisecond, nine had no exact matching callback and one changed subscriptions. The 37 with any earlier adverse warning answer a different question. Four original open samples remain unresolved in the single-archive reports.

Run `python -m tools.ross.audit_abcd_lifecycle <consecutive archive paths>` to check resets across archive boundaries. All six recorded ABCD events had fresh price edges. VBIO supplied five ABCD events and a separate first pullback. Between the repeated $2.34 crosses, the traded reset at 12:35:00 UK closed at $2.31. Between the repeated $2.38 crosses, the reset at 12:39:10 closed at $2.371. This is not permission to re-enter.

Finviz direct acquisition now requests the stock endpoint, with exact archived ticker URLs retained for evidence review. Preserve StockAnalysis and measure Yahoo and Finviz attempts separately from cache hits. Rounded displays spanning the tolerance interval do not corroborate an exact value. Provider transport tests use fixtures. No live Yahoo latency is inferred.

Broker headline routing groups article IDs, keeps issuer and timing checks separate and never automatically qualifies news. Across 894 receipts for 208 IDs, routes were 57 corporate, 14 capital structure, 36 trading status, 21 commentary, 25 continuation fragments, five legal and 50 unresolved. Seven met integrity and timing checks at least once for link review. These counts do not establish issuer-specific catalysts.

Local validation covered 212 targeted tests, 21 generated collector volume checks, two-window rotation, first-minute pacing, float guard cases, callback drain and ZIP publication, and isolated package replay of all 20 recordings. Rebuild the standalone package for future collection only. No change to a running collector, broker or automations.

## Review corrections and field clocks

Use the selected Ross READ_ONLY manager path for continuity, before manual and mock fallback. Only current-cycle automatic ranking rows refresh the stored watch history. The inactive policy helper cannot supply this evidence.

Replay normalizes the CSV spelling False and treats unknown conflict flags as blocked. Replay CANCEL and IB_ERROR at receipt time before equal-time quotes, including a cancellation that precedes a late review. A retired focus request cannot be revived by a new snapshot. Neither correction changed admission on this batch. All 13 opportunities expired.

The first price-ready observations in nine callback paths had a median cumulative volume receipt age of 14.269 seconds. Each had a positive, fully received five-second TRADES interval on the same subscription. The median elapsed time since the interval closed was 3.145 seconds. Receipt age and interval-close age measure different clocks. Retain both for analysis. The interval is recent activity only, never a cumulative numerator, ADV20 calibration or order permission.

Exclude ambiguous counter resets and conflicting clocks from tick comparisons. This removed nine regular-session comparisons. Retained preparation receipts no longer consume the current capture's daily retry. Pending ambiguous requests remain blocked. Failed watchlist writes retain the latest rankings for bounded-backoff retry.

In SIM, a bid reaching the target before the deadline remains eligible when processed after the deadline. Protective stops retain priority. A bid exactly at the deadline uses timeout semantics. Report unresolved exits separately and record when one bid crosses both raised and initial stops. These diagnostics do not establish broker fills.

## Follow-up calibration and SIM controls

Retain a flat positive counter across fresh endpoints as a measured zero against positive historical volume. Reject resets, reference bars outside the request clock and explicitly mismatched connection epochs. The 20-window rerun found no qualifying flat intervals. The 67 premarket and 464 RTH ratios and 44 reconstructed RVOL points were unchanged. Daily calibration rejects weekend, future and pre-open same-day regular-session dates using New York time. These checks do not validate exchange holidays or establish independent units.

After a reconnect, a quiet quote followed by a later SIM exit retains the coverage gap for each comparison policy, even when no entire UTC second was missing. A sampled exit does not establish continuous protection.

## Afternoon extension, 16:30–19:00 UK

Ten further MDC V6 archives passed CRC checks. There were 446 exact five-second to one-minute comparisons and 217 unusable comparisons. Of 390 cumulative tick comparisons, 220 were SPY or QQQ (median 1.180) and 170 other symbols (median 1.128). Compute pooled medians from intervals, never by averaging window medians. Clock bins are New York wall times, not a holiday calendar. Across all 30 windows four of 95 research RVOL points had a partial daily total below already closed minutes. PMAX was 1,000 shares lower at minute 181. Preserve both raw totals and flag the discrepancy without inferring a cause or changing execution gates.

Five natural signals occurred at four distinct symbol and bar times. VBIO had two setup families on the same close. None had a bid receipt within two seconds during the decision window. For VBIO, the youngest bid per event ranged from 17.375 to 58.286 seconds even with fresh trade-clock callbacks. Receipt clocks are counted together only on the same clean snapshot. They do not establish trade age, price validity or fillability.

Of 83 direct SIM entries, 56 exits matched a recorded bid, 16 lacked a matching callback and 11 stayed unresolved. Of 28 losses beyond initial risk, 23 had a matching bid. For the 11 open samples, two windows ended before the 120-second horizon, two had no later eligible stream bid, one had only early bids and six had at least one bid at or after the horizon. Keep these six for full quote and subscription review. A bid alone never closes an open sample. All figures describe research experiments, not broker trades.
