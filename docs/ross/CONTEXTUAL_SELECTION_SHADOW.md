# P01 contextual selection experiment v1

The READ_ONLY scanner prints one [ROSS][SHADOW_V1] JSON record per evaluated symbol per completed selection pass. Compare cycle, watched, focused, actual_drop and decision. The records never enter the ranking, trade, news cache, risk or order paths. Earlier universe limits still apply. A row outside the broker scan cannot be recovered here.

The comparison uses $1–20, gain at least 10%, RVOL at least 5, float at most 20M and a qualifying catalyst. Operational session thresholds remain unchanged. The observed RVOL is the scanner's metric, which can be time normalized. It is not necessarily the same measure used in a trade recap. Unknown, stale, unavailable or invalid data request recovery. A missing feed never counts as a verified failure. Review the provider and float provenance separately before relying on any numeric pass.

Experimental settings for this diagnostic only

- A numeric miss may deviate by up to 10% of its boundary. Two misses are rejected. A single catalyst miss needs leadership and continuation. A prior issuer event is recorded separately and never upgrades current news.
- Quarantine expected phase volumes below 1,000 shares and floats below 100,000 for review. These are conservative research assumptions, not verified errors. Suppress unverified volume units.
- Use ranks 1–3 for leadership, spread up to 1% of bid and price above VWAP. Price exceptions need leadership and liquidity. Float also needs expanding volume. Gain needs higher lows and breakout. RVOL needs expanding and substantial absolute volume.
- Replay requires existing same-clock PatternInputs and three completed adjacent one-minute candles with start timestamps. Use previous valid session data only, including a matching symbol and close. Supply the verified prior session and per-share costs as known at decision time. Shadow focus also requires EMA trend, higher lows, expanding buying volume and at least twice the risk after costs to supplied resistance. It is a research label only.
- Natural scanner rows do not contain this full chart history. They report null chart and false shadow_focus. No extra IBKR subscriptions or historical requests are issued. Replay has no effect on operational Focus 5. There is no automated prior-event ingestion, simulated fill or return estimate in this comparison.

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

### Previous close required for the study

Supply reference_trading_date as YYYY-MM-DD or YYYYMMDD and set
reference_is_previous_completed_session only for a verified prior close.
ADV20 must have completed by the decision time.
The study checks the previous New York trading day against the configured
holiday list and the last selected ADV20 session. An incomplete holiday
calendar can invalidate the comparison. Verify the calendar before use.
The study recomputes the gain from the supplied prices before applying the
10% threshold. It also checks the rounded display for consistency.

### Offline comparison of single exceptions

Call `research_cohort` in the contextual selection policy with the original
quote, news, completed chart, decision clock and documented per-share round
trip costs excluding spread. Supply the prior 20 exchange dates and native
same-minute cumulative receipts for the clock comparison. The policy checks all 20
dates against the configured trading calendar. Verify MARKET_HOLIDAYS covers
the full window before interpreting results. Freeze the group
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


Freeze the catalyst assessment at decision time, including unknown outcomes.
For every non-synthetic screen require the scanner row's `news_asof`.
Every explicit `news_asof` on the row or news record must have a time zone
and be at or before the decision. Legacy synthetic fixtures may omit it.
Publication time alone cannot establish when the scanner assessed the news.

Require explicit `evidence_class` and `mode` on both screen and mark.
The allowed pairs are SYNTHETIC/SIM, NATURAL_READ_ONLY/READ_ONLY,
SUPERVISED_PAPER/PAPER and LIVE/LIVE. These labels describe the supplied
dataset and never authorize trading. Verify provenance at ingestion. For a non-synthetic screen, the chart's
`PatternInputs.candidate_identity` must carry the same positive contract ID
and symbol alias as the scanner row. Synthetic fixtures may omit the chart
identity, but any explicit chart identity must match.
A live feed alone does not establish a live trade. Require a matching
source and quote_received_at_utc from zero through two seconds after the
exact five-minute timestamp, using the screen tolerance. Stale, timed-out
or unmatched quotes count as missing. Partition by_evidence before choosing
first screens. Count invalid input screen labels in rejected_provenance.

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
