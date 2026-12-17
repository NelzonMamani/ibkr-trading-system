# P01 contextual selection experiment v1

The READ_ONLY scanner prints one [ROSS][SHADOW_V1] JSON record per evaluated symbol per completed selection pass. Compare cycle, watched, focused, actual_drop and decision. The records never enter the ranking, trade, news cache, risk or order paths. Earlier universe limits still apply. A row outside the broker scan cannot be recovered here.

The comparison uses $1–20, gain at least 10%, RVOL at least 5, float at most 20M and a qualifying catalyst. Operational session thresholds remain unchanged. For native observations the comparison uses cumulative verified shares divided by the mean of 20 completed daily volumes. The phase estimate is retained for discovery and diagnostic comparison. Unknown, stale, unavailable or invalid data request recovery. A missing feed never counts as a verified failure. Review the provider and float provenance separately before relying on any numeric pass.

Experimental settings for this diagnostic only

- A numeric miss may deviate by up to 10% of its boundary. Two misses are rejected. A single catalyst miss needs leadership and continuation. A prior issuer event is recorded separately and never upgrades current news.
- Quarantine expected phase volumes below 1,000 shares and floats below 100,000 for review. These are conservative research assumptions, not verified errors. Suppress unverified volume units.
- Use ranks 1–3 for leadership, spread up to 1% of bid and price above VWAP. Price exceptions need leadership and liquidity. Float also needs expanding volume. Gain needs higher lows and breakout. RVOL needs expanding and substantial absolute volume.
- Replay requires existing same-clock PatternInputs and three completed adjacent one-minute candles with start timestamps. Use previous valid session data only, including a matching symbol and close. Supply the verified prior session and per-share costs as known at decision time. Shadow focus also requires EMA trend, higher lows, expanding buying volume and at least twice the risk after costs to supplied resistance. It is a research label only.
- The READ_ONLY scanner may request a single completed chart under the limits below. No new streaming subscriptions are issued. Replay has no effect on operational Focus 5. There is no automated prior-event ingestion, simulated fill or return estimate in this comparison.

Run from repository root after capturing the usual operator ZIP

    python -m scripts.certification.ross_shadow_summary PATH_TO_ZIP

The command reads terminal/stdout.log without extraction. LEGACY_FOCUS_ONLY counts older focus evaluations with missing RVOL evidence conservatively. Do not mix those counts with new observations. NO_ROWS or nonzero errors indicate insufficient evidence. Use the exact reviewed release for natural observations. Check existing production decisions alongside the trace. Count distinct opportunities separately from repeated scans.

## Evidence review

The offline ZIP summary separates per-row counts from distinct symbols and distinct (cycle, symbol) pairs. Duplicate rows remain in occurrence counts. The actual_stage counts distinguish focus, watchlist only, outside and unrecorded. None of these counts establish an entry. Malformed shadow rows increment errors and cannot make the reader silently substitute legacy focus results. Older V1 captures retain their originally recorded decisions. The new reader cannot retroactively validate provenance absent from those records.

For scanner rows with volume evidence, check native share units, request identity, quote time and historical basis. Treat float metadata older than seven days or later than the quote as unsuitable for that observation. The seven-day window is a research setting. Replay excludes future or disordered one-minute history and requires a matching observation clock and symbol. These checks do not authorize any orders.

## PRE evidence follow-up

When phase inputs are supplied, recalculate the selected phase ratio using the existing market data function. A mismatch requests recovery. Consistency alone cannot certify share units. Keep the time-normalized diagnostic separate.

A degraded feed may coexist with a confirmed issuer event. A shadow pass under partial coverage requires the scanner's confirmed status, matching symbol, qualification decision and evidence ID, explicit issuer qualification and no veto. Partial coverage alone cannot establish absence. The summary counts bounded article reasons once per row by actual stage. NOT_RECORDED means an older trace lacks that field. NO_DECISION means the current trace had no article decisions. Source attempts are log occurrences by group and HTTP result, including repeated retrievals. Do not equate these with unique articles, verified issuers or unique network calls.

Replay can consume an optional completed five-minute series. Reject malformed or incomplete supplied series. Use the last three completed five-minute bars for nearby support, overhead resistance and trend. A falling sequence of highs and lows vetoes shadow Focus. A missing series provides no extra evidence. This replay never submits orders.

## Unresolved catalyst review

Only completed-bar replay can set technical_review to true. This experimental
label requires four passing numeric pillars, unresolved catalyst coverage,
top-three leadership, a tight spread, price and completed close above VWAP
and the two preceding highs, a rising EMA structure (price > EMA9 > EMA20),
higher lows, buying volume expansion and room after costs. A falling five-minute
trend vetoes the label when that frame is present. The comparison retains
RECOVER_DATA and shadow_focus=false. A second missing pillar, including
unverified RVOL, prevents review. No signal is sent to operational selection.

## Joining a rejected watchlist to a chart

The READ_ONLY scanner trace records replay_status for watched symbols outside
Focus. MISSING_INPUTS is expected in an ordinary scan without charts.
For a controlled replay supply ross_replay_inputs, ross_replay_costs and
optionally ross_replay_priors as maps keyed by symbol. The scan clock must
match the observed clock in each PatternInputs. For offline inputs call
replay_watchlist(watch, focus, news, inputs_by_symbol, as_of=clock, costs=costs).
INVALID_INPUTS and ERROR do not establish that a setup failed. EVALUATED
means a chart was assessed, regardless of its outcome.
The automatic path runs only in genuine Ross READ_ONLY scans with a watchlist,
empty official Focus and no injected inputs. The existing read-only client may
request the longer of one hour or the elapsed session in one-minute TRADES bars for one same-cycle qualified US stock,
including extended hours. The decision minute is frozen before dispatch. The
request has a two-second local budget and respects earlier acquisition deadlines,
cancellation and native pacing. Attempts rotate among eligible names with a
60-second per-client cooldown. Live, paper and mock runs skip this acquisition.
An existing focused candidate skips it too.

Read [ROSS][WATCH_HISTORY] for dispatch outcomes and [ROSS][SHADOW_V1] for
per-symbol results. Require at least 20 adjacent completed minutes ending at
the cutoff. Chart measurements can coexist with unresolved news, volume
or float flags only when the corresponding scanner pillar remains unresolved.
Other chart quality errors still veto replay. Missing costs keep room_after_costs
false. Missing VWAP is never filled with a short-window average. Unverified
RVOL retains its unit_unverified_reason when available. No review or chart
changes Focus, triggers, risk permissions or orders.

## Session VWAP, modeled costs and setup review

For a session VWAP the native callback retains the WAP separately from the
OHLCV fields. Require every completed minute from the start of PRE, RTH or
AH, positive volume and in-range WAP for the same symbol and contract. Compute
the volume-weighted mean before limiting the chart to 50 candles. The chart
records vwap_source. Only the diagnostic copy can use this derived value.

When no cost map is supplied, the unpriced decision remains unchanged.
The separate modeled_review uses the higher of two one-share round trips
(FIXED and TIERED_FIRST). The calculation crosses the quoted spread once,
uses the existing momentum slippage model on each leg and estimates base
commission on each fill. This sensitivity check excludes external fees,
FX and market movement. It cannot establish actual costs or profitability.

Qualified watch charts can reach the existing flat-top, consolidation,
ascending triangle and range breakout detectors. A detected setup needs a
valid entry contract to appear as a trigger candidate. READ_ONLY can then request completed
ten-second bars within the remaining history budget to evaluate the trigger.
Confirmation is observational only. It cannot grant Focus or create an intent. The ZIP summary keeps OFFLINE_MODEL separate
from SUPPLIED counts and rejects pattern reports claiming execution authority.
An unresolved RVOL pillar still blocks these candidates. Calibrate each stock
independently. A contract-specific intraday comparison cannot authorize a
different stock or substitute for paired historical and current volume proof.

## Preparing independent volume evidence

Run `python -m scripts.certification.quote_transport_diagnostic prepare-volume-batch NEW_PRIVATE_DIR PROBE1 COMPARISON1 [PROBE2 COMPARISON2 ...]`
with one to fifty pairs of same-day receipts. Keep receipts private. Set
`ROSS_READ_ONLY_VOLUME_DIRECTORY` to that directory and
`ROSS_READ_ONLY_VOLUME_SHA256` to the returned digest for READ_ONLY only.
Do not combine this with single-stock comparator settings or PAPER release.
Each selected contract needs its own matching evidence.

Run `python -m scripts.certification.ross_shadow_summary --include-symbols PATH_TO_ZIP`
for local symbol diagnostics. Omit the flag for aggregate output.

## Entry review after trigger confirmation

Each trigger candidate now carries an entry_review. A confirmed ten-second
trigger needs a quote received between the last bar's close and the
observation time. The review uses the higher of the ask and the closing
price, requires the ask to hold the breakout level, and checks that the
distance to resistance after round-trip costs covers at least twice the
distance to the setup stop including costs. SHADOW_ELIGIBLE retains
execution_allowed=false. It cannot change Focus, issue an order or satisfy
PAPER release. OFFLINE_MODEL results remain separate from supplied costs.

With --include-symbols, inspect entry_reasons_by_cost_basis alongside
actual_focus_drops and missing_pillars. NOT_RECORDED means an older
candidate lacks an entry review. It does not imply a failed trade.

## Flexible Ross decision-making

Decision record, 17 December 2026. P01 research only. The broader CONTEXT_WATCH
diagnostic above can surface ideas that do not qualify for this study. Keep
the original pillar result and drop reason even when a chart qualifies.
These are project hypotheses, not verified rules used by Ross Cameron.

| Group | Qualification with all other pillars passing |
| --- | --- |
| STRICT | All five pass. Use as the control. |
| UNKNOWN_CATALYST | Coverage unresolved and technical review passes. Explicit absence, adverse news, dilution or stale news cannot substitute. |
| MATCHED_CLOCK | Daily RVOL from 4.5 inclusive to below 5. Require at least 5 times the average cumulative volume at the same New York minute across 20 prior sessions, with a mean of at least 1,000 shares. |
| FLOAT_TURNOVER | Float above 20M through 22M. Verified cumulative shares must cover the entire float at least once. |

All groups require a top-three rank, spread at most 1% of bid, price above
VWAP, rising lows, trend, breakout and expanding buying volume. Use a quote
no older than two seconds and require at least 2R to resistance after costs
at the ask. Reject multiple misses, unverified units, stale data and
blocked candidates. A closed-market display cannot qualify. Price and gain
exceptions remain outside this study.

### Offline comparison of single exceptions

Call `research_cohort` in the contextual selection policy with the original
quote, news, completed chart, decision clock and documented per-share round
trip costs excluding spread. Supply the prior 20 exchange dates and native
same-minute cumulative receipts for the clock comparison. Freeze the group
before looking ahead. Keep strict cases as controls. Unknown catalyst requires
the technical review. For daily RVOL from 4.5 up to 5 require at least 5 at
the matched minute. For float above 20M through 22M require at least one
turnover. These are experimental cutoffs. None grants entry permission.

For each contract and session retain the first eligible observation and
record missing outcomes separately. Use five_minute_mark with a fresh
same-contract bid exactly five minutes later. Compare coverage and net
dollars per share by group and session on later dates. Do not use the mark
as a simulated fill, strategy P&L or evidence of stop execution. Require
separate trade lifecycle replay before considering operational changes.


Use `summarize_research_marks` with pairs of frozen observations and their
five-minute quotes, retaining a missing quote as None. Keep the earliest
screen per New York date, session phase and contract even when a later
screen has a better outcome. Conflicting first records are counted
separately. Report measured and missing counts alongside the mean. Separate
synthetic and natural runs. A group with no measured observations has no
return estimate.

### Release checklist

1. Capture contract-matched unit evidence, ADV20, chart and quote times,
   float provenance, catalyst coverage, VWAP and costs. Collect same-minute
   historical witnesses for the RVOL hypothesis.
2. Compare each group with strict controls on held-out dates by phase.
   Include losses and coverage. Check sensitivity to spreads and slippage.
3. Replay trigger, entry, fill, stop, exit and reconciliation for qualifying
   setups. Review drawdown and net outcomes before changing selection.
4. Require supervised PAPER evidence and a separate LIVE release decision.
   No research label grants order authority.
