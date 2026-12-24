# Ross research register • 24 December 2026

Internal batch based on cabcc93b. Research only. Leave stock selection, execution permissions and deployed stops unchanged. No evidence here enables PAPER.

## Reproduction and interfaces

Use one new output path per run. Pass the same completed MDC coverage bundles to both tools.

    python -m tools.ross.level_replay ten.json RECORDINGS...
    python -m tools.ross.minute_levels minute.json RECORDINGS...

The first tool uses prompt, paired five-second trade bars and 10-second closes. The second uses historical 1-minute TRADES backfills, restricted to the capture's New York date, from 09:30 to 16:00 on the two regular sessions studied. It stops at missing or conflicting minutes, excludes unfinished bars and computes prior session-to-date VWAP from minute WAP and volume. Supply the exchange calendar before using on early closes. Backfills allow retrospective chart analysis only. The 20-bar volume-weighted close is a distinct proxy.

The read-only adapter at_signal(tape, decision) supplies level_context on each market replay row. It requires 21 consecutive traded ten-second bars received by decision time. READY describes available context only. Missing and idle bars cannot confer eligibility. Offline diagnostics in opening.fields_first_2s count raw fields on the bound stream, independently of validation. Compare with first_bid_s. Never create a quote from repeated snapshots.

## Definitions frozen for prospective replication

Approach means a rising close at or below a frozen prior level within the larger of one cent and 0.5%. Slowing means the latest positive change is smaller than the previous positive change. Test 9 EMA seeded with nine observations over a trailing 20-bar window, 20 SMA, volume-weighted close, 12-bar closing high and next whole dollar. Add session VWAP for minutes. Suppress overlapping three-bar outcomes per level per stream. Cross means the next close cleared the frozen line. Held requires both subsequent closes above it. Later up compares the third close with the first subsequent close. Report missing follow-up separately. Multiple levels can describe one move. Neither close is an executable fill.

## Retrospective evidence

Seven bundles, 117 distinct windows including all 49 earlier windows. 137 ten-second level observations at 101 symbol/time pairs. 713 minute observations across 22 and 23 December. Below are minute results conditional on a first close above the line and complete follow-up.

| Level | Held | Later up | Up on 22 Dec | Up on 23 Dec |
|---|---:|---:|---:|---:|
| 9 EMA | 32/45 | 20/45 | 14/24 | 6/21 |
| 20 SMA | 21/31 | 15/31 | 11/16 | 4/15 |
| Session VWAP | 7/9 | 4/9 | 2/5 | 2/4 |
| Prior closing high | 20/36 | 18/36 | 12/22 | 6/14 |
| Whole dollar | 4/7 | 1/7 | — | 1/7 |
| Volume-weighted close | 20/25 | 15/25 | 11/14 | 4/11 |

Slowing approaches to EMA held in 2/9 versus 45/142 for remaining approaches. Evidence is sparse. Same-symbol outcomes are dependent. Use the per-day, equal-symbol and leave-one-symbol-out summaries. Replicate unchanged on unseen days with matched entry and exit books, costs and spread before considering any policy change.

## Engine 3 and PAPER

15,680 chart reviews, 26 signals, 5 without a book. All 21 sampled quote paths had gaps. On complete separate bid callbacks across all 18 mechanisms, gross cents summed over 4 common 120-second opportunities were -19 fixed 2R, -31 adaptive trailing and +2 original FAILED_BREAK. These are overlapping one-share scenarios. Preserve the stricter opening probe separately. No profitability conclusion.

Journal regression tests cover stale stop acknowledgements, fills before submission, delayed bid availability and sale boundaries. A closed journal cannot prove broker readiness. Verify actual owned entry, independent stop acknowledgement, monitoring, sale, reconciliation and fees in supervised PAPER before sign-off.

### Quote timing audit

Five first bids arrived within one second, six more within two, and ten later. Seven of the ten late cases had 50 paired callbacks combined within two seconds. Their market seconds were all earlier than or equal to the entry second. Treat same-second evidence as ambiguous. The remaining three had no paired callback in the interval. One further opening lost coverage after its first bid. Preserve the stricter market-clock check. Measure receipt latency and investigate higher-resolution source timestamps separately. Never promote size-only ticks to fresh prices.

The rerun reproduced the original 26 signals and unchanged exit results. Fourteen had sufficient decision-time chart context, twelve had idle bars. Leave all features in observation mode.

## Contextual exit trial and timing sensitivity • internal batch 15

This observation-only adapter reads a frozen setup, original quote and validated bid path. It requires a positive long risk unit, a valid initial bid above the stop, an ask at or above trigger and 21 consecutive active ten-second candles. The regular-session VWAP study remains separate because it uses historical backfills.

1. Watch for confirmation by the bid. In the first ten seconds, two below-trigger bids at distinct times after confirmation suggest failure. A recovery interrupts the sequence.
2. Respect the initial stop and fixed 2R target. Move protection to entry at 1R. Allow it earlier, after half an R, if the approach slowed without increasing volume, there was a multi-frame reversal warning, or a nearby overhead level was crossed and lost. Keep protection below the current bid. A raised stop applies only to subsequent observations.
3. After a 1.5R peak, trail by 1R. Round the proposed stop down to cents. Never lower it. If the next receipt takes more than two seconds, mark the comparison unavailable. Never infer execution during silence.
4. Compare fixed 2R, adaptive trail, original FAILED_BREAK and the new trial on the same covered callback paths. Independently repeat with the initial bid clock checked from its original evidence time. Use that subset for sensitivity only. Future bid arrival is unknown at entry.

### Results and decision

| Horizon | Common paths | Fixed 2R | Adaptive | Original failed break | Contextual |
|---|---:|---:|---:|---:|---:|
| 30 s | 7 | −17¢ | −17¢ | +1¢ | −1¢ |
| 60 s | 6 | −18¢ | −21¢ | +3¢ | +1¢ |
| 120 s | 4 | −19¢ | −31¢ | +2¢ | 0¢ |

The horizons overlap. These exploratory totals use one simulated share per event before fees, slippage and liquidity effects. The original failed-break baseline leads on these small samples. No activation or parameter changes. Of 26 triggers, five lacked an entry path, seven more lacked context, and one more failed entry checks. Among the remaining 13 only one had a nearby overhead level, and none had the combined slowdown and volume condition or reversal warning. Removing the levels and warnings changed no action at any horizon. Exercise these paths synthetically and collect new days before interpreting them.

Of 21 first bids, 16 arrived after the original bid evidence expired, including six that arrived within two seconds of the entry snapshot. The paired market timestamps in the seven late cases with paired callbacks comprised 21 earlier seconds and 29 ambiguous same-second observations. Preserve ambiguity. Five handoffs survived the original-clock test. Of those only HTCR and RETO had complete matched paths at 120 seconds. The contextual total was +7¢, tied with FAILED_BREAK versus −9¢ for fixed 2R. These two observations cannot establish an edge.

### Evidence to retain

* Preserve the ordered digest list, event ID, setup, original level context, entry_clock, opening.validated_path, context_trial.actions and sensitivity section with every run. A new run ID separates this report schema from earlier versions.
* Run the release-specific Windows SDK checks. Two permanent-ID cases in SDK run 366 hit a 20-second child limit at cycles 2 and 4. The local adjustment changes only the Windows child budget to 60 seconds. All identity, ownership, quarantine and cleanup assertions remain.
* A disabled focus pool cannot supply new bindings. Later focus callbacks cannot repair an interruption. Validate the last applicable protective order acknowledgement before a sale or open resolution. A terminal Filled status alone supplies neither a protective acknowledgement nor a sale receipt. Keep the journal and position reconciliation outcomes separate.
