# Ross P01 evidence replay • 22 December 2026

## Scope and reproduction

Use the previous completed US session in YYYYMMDD and pass each MDC V6 ZIP once. From the project root run `python -m tools.ross.replay_mdc_evidence 20261221 <archive.zip> [more archives]`. Output is one JSON object per archive. Inputs remain unchanged. No broker connection, credentials, orders or promotion to verified selection evidence. Run `python -m unittest discover -s tests -p test_ross_mdc_evidence_replay.py` for synthetic regression cases.

The 20 archives from 11:30 to 16:30 London are quarter-hour windows of a single day. Findings below are in-sample diagnostics. An archive boundary can censor a trigger or exit. Use observation_windows.replay_windows for cross-window position continuity. Never infer a flat position from missing quotes.

## Selection and calibration

- Compare a complete set of 12 five-second TRADES bars on one subscription to a later historical one-minute TRADES bar. Exact repeats do not add shares. Gaps, conflicting duplicates, mixed subscriptions and nonpositive references cannot establish scale. 1,004 matched minute sums agreed exactly. 346 other comparisons were unusable. These requests share an IBKR source.
- Compare cumulative tick 8 changes within the same subscription against historical minutes. Take the latest callback at or before each boundary within two seconds. Exclude opening resets. These are receipt-clock comparisons. The median raw delta divided by historical volume was 1.052 across 67 premarket observations and 1.120 across 473 regular-session observations. None matched exactly. Timing, trade filters and feed definitions could all contribute. Do not fit a multiplier or certify tick 8 from these data.
- Compute a separate research ratio using continuous closed regular-session minutes since 09:30 New York divided by mean full-day RTH volume for the last 20 completed daily bars in the receipt. Require the specified previous session. Exclude premarket, the open minute in progress and today's partial daily volume from the baseline. Preserve fractional history and report dates for calendar review. Use the earliest available pair per contract and cutoff within the archive. The inputs are available only after both history responses end. No retroactive entries.
- 44 points across 13 contracts met the RTH reconstruction checks. PMAX after 15 minutes had 16,771,289 shares over ADV20 of 196,781.60, approximately 85.23x. This is not a matched-time ratio. A verified live numerator still requires independent comparison and the existing calibration gate.

## Recognition and handoff

Use the most recent completed ten-second volume divided by the mean of the prior five consecutive slots. Received idle intervals count as zero. Missing intervals break continuity. Skip boundaries including a conservative 13:00 New York early-close guard. Flag a red close above the largest green volume only if at least one green interval exists. The measure is informational and does not trigger sales. Replaying the raw feed reproduced 6,712 ten-second closes with 6,386 ratios and 696 red-volume flags.

Preserve the original ten-second expiry and connection, trade, price and selection checks. Record specific waiting reasons and the furthest admission stage. Replay with one-second snapshots first, then add timestamped callback updates using the prior known subscription. On the same 13 natural events, eight versus nine reached a price above the trigger with an intact stop but incomplete selection sample. WYY gained a price observation at 14:03:08.122 UK. Neither path produced a complete handoff. This comparison is offline and cannot demonstrate callbacks that the running collector did not record.

## Active management

Expose initial risk, gross realised R, loss beyond the original stop and coverage issues in the generated management CSV. A blocked entry, missing exit or inconsistent result does not receive a return. The offline replay examines the first adverse bid callback on the same stream after entry using only previously armed stops. It does not replace the sampled exit price. For 146 entered direct experiments, 78 showed an adverse callback and 41 showed one more than a second before the sampled exit. A warning is not a fill. For WYY the first such bid was $11.60 against an $11.77 stop, 2.029 seconds before the sampled $10.90 exit. No savings or profitability are inferred.

Keep PAPER_READY and LIVE_READY at NO. Verify using a new read-only run with independent TWS comparison, then repeat across sessions before considering any execution change.
