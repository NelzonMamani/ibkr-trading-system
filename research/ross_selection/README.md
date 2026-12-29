# Ross selection and expansion reports

The client 73 observer can read completed, individual client 71 MDC windows from
`~/RossObservationEvidence/P01_Samples/MarketData/YYYYMMDD/`. The observer never modifies
these files or changes MDC subscriptions. Its own Core and account checks remain separate.
If MDC is unavailable, the observer can still record its own session.

## Contents

Each accepted segment contributes a directory under `mdc/` in the observer's export.
The directory name includes the UTC start and a digest identifying the segment.

- `coverage.json` identifies the source, phase, capture interval, counters and overlap
  with the start of the observer run. The first matching segment can include earlier
  decisions in the same 15-minute window.
- During overnight probes and closed periods, the supplement contains coverage only.
  No overnight venue or executable quotes are inferred. Keep the original MDC ZIPs.
- During PRE, RTH and AH, `selection79.csv` and `selection79_health.json` provide
  decision-time volume, relative volume, float, news, risk and quote checks.
  `expansion79.csv` and `expansion79_health.json` record five-bar activity.
- A `skipped_*.json` entry indicates a malformed or incompatible source. None of
  these reports contain original articles, raw logs, account fields or broker state.

All rows are research observations. Multiple rows can represent one stock or one move.
The code cannot submit orders, clear broker restrictions or establish trade profitability.

## Evidence rules

Volume and ADV20 use a common unit assumption (×1). The daily window requires all
20 completed sessions. Conflicting averages at the latest timestamp are unusable.
A cumulative decrease within the recorded phase and stream is held for review until
the volume recovers. Duplicate values at one instant cannot hide a conflict.
Last-valid cumulative observations require matching identity,
stream and epoch within the same session phase. Their age does not establish quote
freshness. Both bid and ask must be independently recent, with a timely last trade.
Previous-day float receipts can be reused for up to seven days, subject to corporate
action checks. The provider observation sets the age of a float. Later batch or
availability timestamps set the earliest decision that can use it. A known action
can invalidate an older observation even on the same day. Re-fetching the same
identified publication cannot advance its original availability time.
Yahoo takes priority in qualifying disagreements.

Issuer-attributed headlines can be provisional. The reports exclude offset-free IBKR
timestamps by default. Six-hour relevance is evaluated alongside 12-, 24- and
48-hour windows. Risk from attributed private placements remains visible through the
New York date of publication. A later risk flag supersedes an earlier lead once available and cannot alter earlier decisions.

The expansion review assembles five consecutive ten-second bars from timely five-second
trade data. Each bar needs positive volume. A bullish close must exceed the preceding
four highs, finish in the top quarter and have at least 1.5 times the preceding median
volume. Patterns span a single stream in a single segment. Gaps and late receipts reset
the series. There are no simulated fills or changes to management logic.

## Integration and privacy

Call `research.ross_selection.incremental.collect(state_dir, since)` serially from one
background worker. Use an aware start time and a private state directory unique to the
run. The return value maps relative archive names to bytes. Write each batch promptly.
The local SQLite index marks processed inputs at handoff. After an interrupted export,
the source ZIPs can be replayed into a fresh private state directory.

The poll reads only finalized `*_MDC7_*.zip` files in dated directories. Partial files
and four-hour bundles are excluded. It loads earlier evidence for the preceding nine
days in batches. The defaults process up to 32 files and at most two new reports per
poll. A quiet poll can mean that history is still loading. Keep SQLite and raw evidence
out of shared exports. This reader works with the MDC 7.8.4 and 7.9 input layouts.

The optional standby rotation helper is covered by synthetic tests. Client 73 does
not call the helper or take over client 71's data requests. Research-only ranking
helpers accept partial inputs for historical experiments. They have no authority
over Core selection, broker permissions, entry or exit.

## Offline checks

Run these commands from the original repository root with Python 3.12 and timezone data.

```powershell
python -I -B research/ross_selection/checks.py
python -I -B research/ross_selection/feed_checks.py
python -I -B research/ross_selection/synthetic_checks.py
python -I -B research/ross_selection/window_experiment.py
```
