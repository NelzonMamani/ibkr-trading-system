# Ross Momentum P01 decisions · 21 December 2026

These decisions supplement [contextual selection](CONTEXTUAL_SELECTION_SHADOW.md)
and the [collector guide and diagrams](../../tools/ross/FOCUS_OBSERVER.md).
Track alongside GitHub checkpoints #1257 and #1303. Changes to trading authority
require separate review. PAPER_READY = NO. LIVE_READY = NO.

## Names and boundaries

Market Data Collector (MDC) V6 is the read-only application. Market Data Engine
(MDE) is the name for shared acquisition, normalisation, quality checks, storage
and distribution. It is an architectural boundary, not another process to deploy.
The application includes a Market Data Recorder. Completed ZIPs are Market Data
Archives. A run is a Data Capture Session. Use Feed Health Monitor, Data Quality
Report and Market Replay Engine for those respective responsibilities.

Generate Market_Data_Collector_v6.py and Start_Market_Data_Collector_v6.ps1
from the existing builder. Preserve V5 inputs, archive schema 5.0, directory,
client lock and replay readers. Identify the application by collector_version.
Retain existing configuration, report and replay modules and compatibility names.
Do not copy services to introduce new names.

Share one subscription per instrument, channel and compatible session settings.
Publish contract identity, connection and request IDs, market time, receipt time,
availability, source, units and gaps. Reuse raw trades, bid/ask, cumulative volume,
daily history, scanner ranks, benchmark series and corporate events. Track
subscriptions and rank changes so replay can distinguish missing coverage from
inactivity. Preserve 15-minute archives and reconnect boundaries. Never overwrite
raw capture with a derived result. Keep high-resolution work bounded to protect
latency. A ranked universe is a selected sample. It cannot validate every strategy.
Only P01 is in scope. Strategy-specific policies own selection, setups and exits.

## Eight priorities and acceptance evidence

1. Float. Retain Finviz and StockAnalysis page evidence and provider failures.
   Use the existing FloatProvider for untried providers including Yahoo Finance.
   Record identity, age, display precision, conflicts and the 20M boundary.
   Symbol-only agreement stays review-only. Demonstrate independent corroboration.
2. Volume. Compare fresh native shares and daily history to independent TWS
   evidence on the same contract and connection. Record recheck reasons. Require
   verified share units and 20 completed sessions for the daily RVOL calculation.
   Keep time-normalised scanner RVOL distinct. Never guess a scale factor.
3. Catalyst. Reuse canonical fast RSS, extended fallback and targeted issuer
   queries. Preserve IBKR IDs, publication clocks, duplicate clusters, issuer
   linkage and independent sources. Flag offerings and private placements.
   A title match alone cannot qualify an event. A feed outage stays unknown.
4. Timeliness. Measure five-second callback arrival, ten-second close, review
   completion and subsequent book availability separately. Preserve one-minute
   and five-minute context. Rebuild after gaps and measure recovery on natural data.
5. Lifecycle. Require a fresh cross and a reset for repeated ABCD opportunities.
   Subscription changes cannot create an additional entry for the same event.
   Verify natural sequences across adjacent archives.
6. Handoff. Allow independent chart review and independent management tests.
   Sequential admission requires bound selection evidence, reconfirmed setup,
   current ask above trigger and viable protective bid. Historical signals
   must never enter the order path.
7. Recovery. Exercise stop and exit races, partial fills, disconnect, restart,
   rejects and independent concurrent positions. Reconcile broker ownership,
   outstanding protection and pending exits before any retry or re-entry.
8. Supervised one-share PAPER proof requires explicit authorization, a natural
   qualified entry, confirmed protection, verified exit and reconciled flat state.
   No simulation result grants that authority.

## Flexible selection

Keep the five-pillar baseline of price, gain, RVOL, float and catalyst.
Compare strict selection with the existing four-of-five contextual shadow.
Record which pillar missed, its value, threshold, source, time, compensating
evidence and reason. A single verified exception can merit manual review.
Missing, stale, ambiguous or uncalibrated inputs require recovery. Never turn
a technical signal into a substitute for execution safety or a financing veto.
Keep the shadow out of order admission. Compare outcomes by session and setup
before considering a policy change.

## Engine 3 experiment

Use the same stock, event ID, initial stop and one-share simulated entry at
the observed ask. Initial R is entry ask minus initial stop. Evaluate exits
on subsequent eligible bids. The original protection takes priority. Record
stop shortfall. No assumed fill at a skipped stop. Retain the existing
120-second research timeout. Never manufacture an exit at archive end.

| Policy | After a bid reaches +1R | Profit exit |
| --- | --- | --- |
| FIXED_2R | Keep original protection | Bid reaches +2R |
| BREAKEVEN_2R | Raise software stop to entry | Bid reaches +2R |
| TRAIL_1R | Follow the highest eligible bid one initial R behind | No fixed cap |

TRAIL_1R remains the baseline. In offline FOCUS_STREAM_SIM rows inspect
exit_comparison and entry_context in ross_tests.jsonl. Compare only MATCHED
groups. Report blocked, incomplete and gapped cases separately. Gross R omits
fees, latency and market impact. A stop at entry does not guarantee zero loss.

Use up to six closed 10-second bars for green, red and unchanged raw volume.
Candle direction does not identify the initiating buyer or seller. Require
34 consecutive bars for MACD. The VWAP is a typical-price estimate over the
retained consecutive window, never a session VWAP. Record these as entry
features only. Use the existing indicator implementations.

Next evaluate breakout versus confirmed pullback entries separately from exits.
Compare trailing below a confirmed higher low, weakening volume and MACD,
and loss of verified session VWAP using only evidence available at each decision.
Never widen the original stop. Simulate partial exits only with sufficient shares.
Separate new setups from repeated callbacks. Keep concurrent account exposure
and cash constraints explicit. Measure net R after costs, adverse and favourable
excursions, drawdown, missed fills and data coverage on held-out trading days.
Retain the baseline until independent sessions support a change.

## Engine 3 decision record · 21 December 2026

This is an offline research comparison. Treat all three exit variants as
system hypotheses until the relevant teaching is documented. A single
example of discretion cannot establish a general rule.

### Why an entry is blocked

For a long trade let A be the observed ask, B the bid and S the planned
initial stop, all in cents. Require a valid quote and 0 < S < B <= A.
The entry risk R = A − S, spread = A − B and remaining buffer = B − S.
Spread in R = (A − B) / R. If the buffer is zero or negative, the bid
already touches or breaches protection. Reject instead of moving S to
accommodate the spread. This is necessary but insufficient for approval.

The 14:30 UK MYND diagnostic on 21 December used A = 167, B = 166,
S = 166. R was one cent and spread consumed 1R. The result was BID_AT_STOP.
This stop comes from the direct SIM fixture. It is not a Ross setup stop.
Across 48 archives, 257 archived direct entries outside SPY and QQQ were
rechecked on their original sampled paths. 115 had bids at the stop, 73
below it, 65 had gaps and 4 were incomplete. No matched group could rank
the policies. This is a diagnostic of coverage and entry assumptions,
separate from the historical trigger count. Replaying across multiple ZIPs
can change the horizon and sample count.

### How to interpret the exit record

- Use one event and entry across policies. The three rows are alternatives,
  never three simultaneous positions. Keep E3_DIRECT_SIM separate from
  FOCUS_STREAM_SIM. A missing focus selection retains its reason and has no
  comparison. Never promote a rejected candidate to a fill.
- The fixed target is A + 2R. The breakeven variant raises the software
  stop to A once a bid reaches A + R. The trailing variant then raises the
  stop to max(previous stop, highest eligible bid − R). A later eligible
  bid may cross it. Use actual sampled bids, including shortfalls. Retain
  original stop precedence. This is a software experiment, not a broker
  order modification.
- Gross R = (exit bid − A) / R. Observed favourable excursion =
  max(0, highest bid − A) / R. Observed adverse excursion =
  max(0, A − lowest bid) / R. Include the entry spread, stop measuring
  at each policy's exit and suppress excursion scores for nonmatched groups.
  The sampled extremes cannot certify intrasecond highs or lows.
- Gross results exclude costs. For a one-share study subtract measured
  round-trip costs in cents before dividing by R. Never deduct the spread
  twice. Never rank policies from a single day or incomplete comparisons.

### Transcript review protocol

For each extract record the video, time range, session, symbol and setup.
Separate what the trader said, what the chart actually shows, and what
the implementation infers. Assign one or more engines. For each proposed
rule record the required inputs and units, when each became available,
a formula or explicit decision table, the action, alternate action,
invalidation, missing-data response and a counterexample. Link each rule
to the existing implementation, a positive and negative replay test and
an out-of-sample comparison. Label unverified interpretations as hypotheses.

Start with Engine 3. Track initial protection, whether a stop was raised,
the evidence available before that change, whether it was a manual exit,
partial trim or stop execution, and the conditions for another entry.
Then reconstruct Engine 2's trigger and reset. Finally check Engine 1's
selection facts and any exception. A later outcome cannot justify an
earlier decision. Preserve disagreement between sources for review.

## 22 December 2026 · readiness and quote recovery

The SDK and research environments have different dependencies. Check the
actual SDK interpreter before prompting for an account, and use the build
interpreter for research. Allow preparation from the original application
ZIP so the active collector can keep recording without file replacement.
Keep optional research failures visible per archive. Do not fill absent
float or news evidence with later observations.

In Engine 3 replay reject a broker error or feed conflict attached to the
quote itself even when its outer record looks clean. Once a path has supplied
market type or callback timing evidence, require those fields on later
samples including reconnects. A rejected sample must not consume a recovered
request ID. This prevents a stale quote from appearing to be an exit or
moving a simulated stop. Keep incomplete intervals visible and retain the
existing live protective-order policy. A simulation cannot verify a broker
position after disconnection.

## 22 December 2026 — evidence quality

A timed-out or incomplete Engine 2 replay has unknown coverage. Keep its
other observations and exclude it from claims of zero triggers. In windows.json
report quote callback integrity and bid and ask receipt gaps separately by
subscription. Silence may reflect unchanged prices. Receipt gaps cannot measure
exchange latency or certify a fill. Legacy V5 files cannot reconstruct those
callbacks. See [Ross video review](ROSS_VIDEO_REVIEW.md) for the decisions
that still need chart, tape and commentary evidence.

## Persistent public float receipts

MDC V6 uses ~/RossObservationEvidence/float.sqlite3 by default. ROSS_FLOAT_DB can point both collector and research subprocess at a different local file. The research table stores the original timestamp and receipt per provider, symbol and IBKR contract. Scanner selection uses its existing separate symbol_fundamentals table. Research cannot overwrite it.

A positive result lasts 24 hours from receipt. A failed attempt suppresses retries for 15 minutes. An explicit 401, 403 or 429 pauses the entire provider for an hour or longer when a larger integer Retry-After is available. Generic Yahoo request errors pause that provider for a minute. Calls to the same provider are spaced by at least one second after completion, with a 60-second crash lease. Busy workers defer after six seconds. No provider is called when the cache cannot be opened. These are initial operational defaults, not provider guarantees.

Cached values remain visible as research evidence. The replay never treats them as a new independent page observation. After a confirmed change to share capital call observer_float_cache.invalidate(symbol, con_id) before refreshing. Automatic corporate action invalidation is pending. An optional ROSS_FMP_API_KEY enables an FMP check when the Yahoo worker cannot supply a value. No key is needed for ordinary cache operation.

Rebuild the collector from the pinned V5 source and start it in a new session to apply these changes. Existing processes and archived recordings are unchanged.

## Prepare float before recording

After account verification and scanner subscription, the standard scheduled run uses its existing five-minute warm-up. One daemon worker reads current scanner ranks under a short lock and performs network and database work after releasing it. It prioritizes the highest ranks, considers at most 50 distinct ranked contracts, skips unranked pins, and sends research batches of up to five to the separate float bridge. The public-page cache refreshes positive entries within ten minutes of expiry during preparation. The normal provider cooldowns still apply.

New prep work stops 30 seconds before the scheduled start. Already running calls may finish. A late launch skips bulk work. Recording never waits for the queue. The existing focus workers still perform demand lookups on a new contract, an expired or invalidated receipt, or a missed prep request. Preparation is best effort. The scanner may publish no names before premarket. Cache hits remain research evidence and do not grant selection or execution permission.
