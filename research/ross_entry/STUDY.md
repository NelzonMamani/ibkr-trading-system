# Offline Ross momentum comparisons

These helpers run on local data. They have no order interface and change no broker, account or production settings. The quote and completed-bar experiments answer different questions.

## Quote replay

Use the normalized contract-specific, receipt-ordered quote rows in this package. Prices are integer cents and times are UTC microseconds. Keep the source time at its original precision. A whole-second source feed can skip a second of eligible data when an arrival threshold moves by one millisecond. Do not interpolate an earlier fill.

- Run `confirmation.confirm_entry` on an eligible sized plan. It can reject a deteriorating book or request another quarter second of evidence while preserving the original price ceiling and expiry. Start the full latency delay after the observation. A confirmed time is only the earliest eligibility bound. Check the book again for the actual fill.
- Use `continuation.review_continuation` only for an already identified discretionary sale after a stalled gain. Five completed seconds of price and size evidence can support deferral to the original plan. A lone modest bid advantage is insufficient. Missing evidence cannot justify a hold. Preserve protective exits, fixed limits and the original expiry.

## Bar replay

Run from the repository root with Python 3.10 or later. Supply an exchange calendar and normalized regular-session bars in a local CSV. Keep the input and outputs outside the repository.

```text
day,symbol,slot,opening,high,low,close,volume,session_slots
2025-01-06,DEMO,0,201,205,199,204,8000,26
```

Prices here are also **cents**, including fractional cents. Volume is whole shares. Slot zero starts at the regular open. Include zero-volume slots as recorded. A gap ends the prefix for new alerts. Use a new instrument key after splits or changes in contract identity. Dollar thresholds require as-traded prices. When earlier quotes are back-adjusted, include an optional `valid_from` column with the first usable ISO day repeated on every row for that key. The loader skips earlier bars. Exclude histories with unknown price basis. Session length is the scheduled number of bars including early closes. Supply data on both sides of the test date.

```sh
python -m research.ross_entry.study_cli bars.csv --minutes 15 --test-from 2025-02-03 --ledger trials.jsonl
python -m unittest discover -s tests -p 'test_ross_*'
```

The optional ledger must be a new file. It contains all 504 training comparisons. Repeat at successive boundaries with input ending on the last day of each disjoint test block. Use a fresh account per block. Compare five-minute and fifteen-minute runs separately.

1. Test an opening range, three-bar breakout, pullback, VWAP reclaim and three combinations. Compare six gates for trend, activity and setup agreement, three close locations and four exit rules. Same-slot cumulative relative volume uses up to 20 prior sessions and needs at least three. The current session never supplies its denominator.
2. Compare a plain breakout with two fixed alternatives. The entry variant requires range expansion, trend, elevated volume and a close in the top 35% of the candle. The blend allows all setup families with those trend, volume and close checks plus a trailing exit.
3. The adaptive choice requires at least eight priced trades on three dates, no open exits and a positive net result under both standard and additional two-cent per-side costs. Rank by the worse net and then ordinary net. Require improvement over an eligible baseline. A null selection means abstention. A null win rate means no priced exits.
4. Wait one complete bar after a signal and use the next active opening price at the planned slot or skip entry. Include gap-through fills. Signal-based exits also wait a full bar. A gap through the stop at entry uses the following open. Defer an unavailable sale until an active open, or flag the position unresolved and withhold account net. These are bar proxies. They cannot establish queue position, intrabar protection or 500 ms execution.

Each account starts with $2,000 cash. Reserve at most $185 per trade with a $2 modeled stop budget and a one-percent signal-volume ceiling. Gaps can exceed that budget. Hold one at a time, once per instrument per day. Keep proceeds unavailable. Stop the day after three consecutive losses or a $10 loss. The existing fee model charges each side $0.005 per share with a $1 minimum capped at 1% of value. Adverse price movement is at least a cent or ten basis points rounded up per side, plus the stress increment.

## Separate pre-entry forecast

The extra forecast is independent of the rule grid. For each breakout it compares a fixed set of price, range, volume, trend, VWAP and pattern features with earlier isolated entry simulations. Keep the nearest observation per instrument and session, then take at most 24 of these. Require 12 observations over at least three sessions. An unresolved neighbor blocks the estimate. The filter requires positive average net returns at both costs before a shared-account simulation can admit an entry. These averages are estimates from the selected sample and may be poorly calibrated. A skipped entry has no realized profit.

## Experiment log

A price-basis audit excluded 543 pre-split bars for two instruments. The corrected four disjoint fifteen-minute evaluation blocks produced 4 wins in 26 completed breakouts and a $17.3598 loss. The fixed entry check produced 3 wins in 21 and a $14.1943 loss. The trailing blend produced 4 in 24 and a $14.0773 loss. A separate five-minute check lost on all three baseline trades. In five rounds the automatic selector never qualified a rule. The forecast also abstained throughout. It was added after reviewing the first results and needs fresh evaluation. The watchlist came from previous research, so the results are conditional on that universe. None of these results supports deployment.

The quote timing and discretionary exit checks reproduced the prior private replay. The change in exit choice was concentrated in a single example. Historical reference winners are regression controls. They do not measure future hit rate.

## Background

- [Opening range breakouts and stocks in play](https://alexandria.unisg.ch/server/api/core/bitstreams/3c2989c4-688d-4d78-8a71-f02690990d51/content)
- [The Price Impact of Order Book Events](https://arxiv.org/abs/1011.6402)
- [Backtest overfitting and model selection](https://www.davidhbailey.com/dhbpapers/overfit-tools-at.pdf)
