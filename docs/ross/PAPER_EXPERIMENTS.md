# Ross PAPER research workflow

The supervised release remains standalone ABCD, MICRO, one share and one attempt. No execution permission comes from a replay or a manual focus list. Never use the read-only MDC client for order entry. A separate live recording requires separate, compatible client assignments. Do not run two clients with the same ID.

## Record

The supervised operator writes ross-paper-<run>.jsonl next to decision-trace.jsonl in its private evidence directory. A directly constructed environment release defaults to RossObservationEvidence/Paper under the home directory. Keep recordings outside Git. The journal records the watchlist, evaluated focus and setup symbols when the strategy reaches evaluation. It records available signal fields, risk and submission events, management intents and observed callbacks on the entry contract. The run identifier identifies one release and cycle identifies one evaluation. Disabled releases do not create a journal.

After the initial release check attaches the recorder, each existing price and size callback retains its field receipt time, feed type, request and connection epoch. No additional subscription is opened. A management bar may still be forming. Do not label it a completed close. The operator and MDC both default to client 71. Keep those runs separate.

An entry review or submitted order is never proof of a fill. Match broker order IDs, executions, charges and terminal inventory to the independent owned order ledger. A commission received before its execution may be absent. Reject missing END, incomplete=true, absent receipts, duplicate executions or ambiguous ownership. A writer failure blocks new dispatch once detected. It cannot cancel an existing order. The journal is supplementary and is never restart authority.

## Compare

Run from the repository root on sealed research ZIPs. This command only reads archives and creates a new local report.

```powershell
python -m tools.ross.exit_scorecard --output "$HOME\RossObservationEvidence\score-001.json" .\window1.zip .\window2.zip
```

The command deduplicates identical ZIPs, rejects overlapping entry identities and separates SPY and QQQ. It replays direct one-share SIM anchors with a synthetic stop, independent of the supervised broker trade. The existing natural handoff comparison also evaluates 3R using the setup stop. Neither lane simulates actual fills at the broker. Keep the PAPER journal and both SIM populations separate.

For direct SIM, compare fixed 2R, fixed 3R, breakeven after +1R with a 2R target, a 1R trail and spread deterioration. On each path use the same initial ask and risk. Exit at observed bids. Only complete MATCHED comparisons enter the mean gross difference against 2R. Missing seconds, reconnects and subscription changes disqualify paths. A null mean indicates no usable pairs. Inspect stop events, bid gaps and shortfall before interpreting performance.

## Update the checklists

For each dated run append the checklist ID, evidence reference, expected outcome, observed outcome, PASS/FAIL/UNKNOWN and next change. Keep original evidence private. Distinguish a correct exit at a loss from a failed exit. A forecast needs a timestamp, a fixed outcome horizon and an out-of-sample score. Signal confidence alone is not a calibrated probability.

On 23 December 2026 the 32-window sample had 102 stock anchors, 100 gapped and two incomplete. The median largest interval between usable bids in the 100 completed fixed 2R paths was 23.507 seconds. All 100 had missing seconds and four had stream replacement. For 36 paths the sampled bid fell below the fixed stop. No clean comparison supported a policy change.
