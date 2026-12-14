# P11 earnings reaction replay

An earnings release supplies a dated thesis. A completed price pattern supplies an entry, an invalidation price and a side. For a continuation the thesis and trade must agree. For a reversal the initial earnings signal and the trade must oppose each other. A later-session entry also needs a measured drift signal aligned with the trade. A positive earnings surprise alone never produces a research fill.

## Inventory and composition

The policy owns five family IDs. The research inputs distinguish multiple ways of qualifying for each family. A long and short version of the same price pattern share a family. A catalyst layered onto a price pattern counts as evidence for one trade.

| Policy family | Supported price choices |
| --- | --- |
| SF_EARNINGS_REACTION | Initial unbroken gap drive |
| SF_EVENT_CONTINUATION | Opening-range break and retest, first pullback, post-gap base, VWAP reclaim, VWAP hold |
| SF_OPENING_RANGE_BREAKOUT | Break of the first five complete regular-session minutes |
| SF_RANGE_EXPANSION | Wide directional breakout, extension beyond the pre-release straddle-implied band, verified intraday release or halt resumption price discovery |
| SF_EVENT_REVERSAL | Gap failure through the prior close, opening-range trap, return inside a breached straddle-implied band |

The twelve opening-session price structures each have explicit LONG and SHORT variants. The two intraday-release and resumption methods infer direction from a five-minute local discovery range followed by a breakout. The instrument traded is the stock, including for straddle-referenced decisions. The ATM call and put supply the pre-release expected-move estimate.

| What qualifies the event | Method choices |
| --- | --- |
| Headline EPS | Consensus surprise, narrowing/widening loss, turn to profit/loss, dispersion-scaled surprise |
| Operations and quality | Sales surprise, EPS and revenue confirmation, margin surprise, operating cash-flow confirmation, GAAP and adjusted-EPS confirmation |
| Outlook | Forward guidance versus consensus, revision versus prior guidance, beat and raise/miss and cut, conflicting headline and guidance with direction taken from guidance |
| Conference call | Shift in prepared management tone, incremental Q&A tone, prepared-versus-Q&A divergence |
| Drift after original reaction | Analyst EPS surprise, seasonal standardized unexpected earnings, EPS and revenue corroboration, announcement abnormal return, analyst revision breadth, muted reaction with later confirmation |
| Attention conditions | Friday announcement, crowded reporting day or market-moving announcement day with a muted first reaction and later confirmation |

## Inputs, risks and timing

Supply an EarningsResearchCandidate to the normal EVENT_EARNINGS_REACTION watchlist in SIM. Bind the release to the symbol, contract, stable event ID, source, release time and time first received. Freeze estimates before the announcement. Fundamental input includes fiscal period, currency/unit, reporting basis, expected value and its publication timestamp, actual value and its observation time. For transcripts keep the completed call and comparable historical transcripts as of publication. Delayed methods require consecutive dated observations and the method-specific evidence. Market inputs include contract-matched, timestamped completed one-minute trade bars, prior close, relative volume, and bid/ask quotes with displayed sizes. The normal runner requires a covered exchange session, RVOL of at least 1.5, sufficient spread quality and executable quote confirmation.

For an opening-range long, mark the first five bars' high and low. Require the price method's gap, volume and completed close above the high; require an executable bid above that level. Place the simulated stop at the range low. Derive a target from the distance between the ask entry and the stop multiplied by the chosen R target. On a short use the reverse geometry, require an executable ask below the level and confirm borrow before simulation. Intraday releases and confirmed reopening use their own event-anchored range. A scheduled resumption alone cannot supply trading evidence.

Delayed PEAD campaigns may specify a bounded schedule of covered future exchange closes; otherwise the exit deadline is intraday.

For repeatability, store the SQLite campaign via EarningsStore.enter and feed subsequent executable quotes to EarningsStore.review. Mark portfolio exposure and reconcile settlement using the store. A stop, target, time limit, adverse revision or new report triggers liquidation subject to available quote depth. Short replays also need dated borrow evidence and collateral. Reopening the same database resumes partial exits. Quantities depend on cash, risk and depth. Review executable buys at ask and sells at bid. The strategy runner emits ideas; a replay driver must pass those ideas and subsequent observations into the store.

## Validation boundary

Run the P11 unit and runner tests, the legacy earnings replay tests, and the strategy package tests. These cover deterministic invented inputs. Real timestamped publication feeds, transcript history, option quotes, analyst estimates, market history and borrow/settlement receipts must be supplied by a replay driver for an empirical evaluation. Hold out entire earnings seasons before evaluating net returns. Include delisted firms and execution costs and report per-family trade counts, expectancy, tail losses and turnover. The SIM adapter blocks PAPER, READ_ONLY and LIVE strategy entries.
