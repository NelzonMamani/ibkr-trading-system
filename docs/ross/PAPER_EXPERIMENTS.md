# Ross PAPER research workflow

The supervised release remains standalone ABCD, MICRO, one share and one attempt. No execution permission comes from a replay or a manual focus list. Never use the read-only MDC client for order entry. A separate live recording requires separate, compatible client assignments. Do not run two clients with the same ID.

## Record

The supervised operator writes ross-paper-<run>.jsonl next to decision-trace.jsonl in its private evidence directory. The operator owns and closes the writer even if Core construction fails. Directly constructing a release outside that scope does not start a recorder. A configured recording directory without an active scope blocks release. Keep recordings outside Git. The journal records the watchlist, evaluated focus and setup symbols when the strategy reaches evaluation. It records available signal fields, risk and submission events, management intents and observed callbacks on the entry contract. The run identifier identifies one release and cycle identifies one evaluation. Disabled releases do not create a journal.

After the initial release check attaches the recorder, each existing price, size and last-trade timestamp callback retains its field receipt time, feed type, request and connection epoch. The operator can open up to five additional live market data streams for evaluated US stock contracts on the same PAPER connection. These streams use separate request IDs and never provide entry authority. A management bar may still be forming. Do not label it a completed close. The operator and MDC both default to client 71. Keep those runs separate.

An entry review or submitted order is never proof of a fill. Match broker order IDs, executions, charges and terminal inventory to the independent owned order ledger. A commission received before its execution may be absent. Reject missing END, incomplete=true, absent receipts, duplicate executions or ambiguous ownership. A writer failure blocks new dispatch once detected. It cannot cancel an existing order. The journal is supplementary and is never restart authority.

## Continuous focus coverage

The recorder starts focus streams before setup evaluation. An emitted signal reserves its stream for 125 seconds to cover the 120-second comparison and the next quote interval. A full set of pinned streams delays coverage for new names. Once the supervised entry attempt is consumed, existing streams remain in place until disconnect. No new background thread submits requests.

Inspect coverage for request ID, connection epoch, valid live bid count, first and last bid and the largest observed interval. Zero receipts are recorded explicitly. A request sent to IBKR does not prove a live subscription. Missing intervals measure gaps in received prices and do not identify why a quote was absent. A delayed feed, broker error or ownership change must never be bridged into the same comparison.

## Automatic comparison after verified shutdown

The supervised operator writes a private ross-paper-<run>.experiments.json alongside its journal. This is an offline analysis of emitted Engine 2 intents, including those blocked by later risk checks. It never creates an order. A matched research result does not certify the corresponding broker trade.

Each intent is joined to its evaluated focus and contract in the same cycle. A continuous request takes priority over an overlapping scanner snapshot. The study requires a structural stop and one confirmed live book with fresh bid, ask and last-trade time within two seconds following the signal. A supplied entry price bounds the ask. The study does not stitch different requests together or open new subscriptions. If snapshot subscriptions end, incomplete paths remain visible. Signals are deduplicated by cycle, symbol, family and trigger. Counts across cycles are observations, not unique setups.

All five policies use the same ask and initial stop. Only matched non-benchmark stock signals contribute to the mean gross R difference. Results show the number of signals separately from distinct contracts. Missing END or incomplete evidence invalidates the journal. A missing or failed review requires inspection of the original broker evidence before interpreting any position.

## Archive comparison

Run from the repository root on sealed research ZIPs. This command only reads archives and creates a new local report.

```powershell
python -m tools.ross.exit_scorecard --output "$HOME\RossObservationEvidence\score-001.json" .\window1.zip .\window2.zip
```

The command deduplicates identical ZIPs, rejects overlapping entry identities and separates SPY and QQQ. It replays direct one-share SIM anchors with a synthetic stop, independent of the supervised broker trade. The legacy natural handoff and MDC archive report keep their original three-policy format. The automatic PAPER study and the direct SIM scorecard include 3R. Neither lane simulates actual fills at the broker. Keep the PAPER journal and both SIM populations separate.

For direct SIM, compare fixed 2R, fixed 3R, breakeven after +1R with a 2R target, a 1R trail and spread deterioration. On each path use the same initial ask and risk. Exit at observed bids. Only complete MATCHED comparisons enter the mean gross difference against 2R. Missing seconds, reconnects and subscription changes disqualify paths. A null mean indicates no usable pairs. Inspect stop events, bid gaps and shortfall before interpreting performance.

## Update the checklists

For each dated run append the checklist ID, evidence reference, expected outcome, observed outcome, PASS/FAIL/UNKNOWN and next change. Keep original evidence private. Distinguish a correct exit at a loss from a failed exit. A forecast needs a timestamp, a fixed outcome horizon and an out-of-sample score. Signal confidence alone is not a calibrated probability.

On 23 December 2026 the 32-window sample had 102 stock anchors, 100 gapped and two incomplete. The median largest interval between usable bids in the 100 completed fixed 2R paths was 23.507 seconds. All 100 had missing seconds and four had stream replacement. For 36 paths the sampled bid fell below the fixed stop. No clean comparison supported a policy change.
