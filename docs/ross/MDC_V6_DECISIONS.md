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
