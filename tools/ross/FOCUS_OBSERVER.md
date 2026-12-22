# Market Data Collector (MDC) V6 for Ross P01

See the [design decisions and Engine 3 experiment](../../docs/ross/MDC_V6_DECISIONS.md).

Use this separate Windows build after V5 finishes. Never run two observers on client 71.
Keep the original V5 package and all recordings. The new build retains the V5 lock,
PAPER account check, local port 7497, SDK verification and 15-minute archive layout.
Keep TWS Read-Only API enabled. No account orders or execution authority are added.

## Build and validate

From the full repository root, use the Python environment containing the
research dependencies. Supply the original V5 application ZIP or its
extracted folder and a new destination. A recording ZIP is not an application.
The example paths are placeholders. The builder reads only the pinned
program and dependencies and never writes to the V5 folder.

    python tools/ross/build_focus_observer.py C:\Ross\V5 C:\Ross\FocusStudy
    & C:\Ross\FocusStudy\Start_Market_Data_Collector_v6.ps1 -CheckOnly
    python -I C:\Ross\FocusStudy\Market_Data_Collector_v6.py --preview 2026-12-22

The PowerShell check uses the launcher's SDK interpreter. It validates the
application hash, SDK and stream interfaces, replay bundle and research
workers before requesting an account or opening a broker connection.
It does not reserve client 71 or test market permissions. The Python-only
--self-test checks replay and research without validating that Windows SDK.
A successful replay test with DEGRADED imports still needs attention.

The 22 December 2026 preview contains 64 quarter-hour windows from 09:00 UK
through 01:00 on 23 December. Use the preview for the intended trading date.
For calibration, retain an independent local comparison or configure the
optional TWS full-share display regions. Never include private fields.
After the first ZIP seals, run the following from the repository root.

    python tools/ross/Ross_V5_Summary.py 20261222

Check for five-second callbacks, ten-second closes, review delays,
STREAM_STALLED, volume comparison states and provider errors. NO_ONLINE_ATTEMPT
means the interval had no online job for that lane. NO_RETURN means none
returned. Neither proves an absence of news or a failed provider. A returned
worker may still report unavailable sources. Historical trigger counts and
the live focus journal are separate.

The launcher checks the new observer digest. The observer checks the original replay,
time zones and separate focus code archive. Run Start_Market_Data_Collector_v6.ps1 only
after the earlier observer exits. Keep all extracted files together. Windows, the
specified IBKR SDK and appropriate live market data permissions are required for capture.

## Evidence

The scanner's five highest ranks receive separate five-second TRADES subscriptions,
including extended hours. An unranked pin keeps its original V5 coverage. The study
limits new bar subscriptions to 20 per 601 seconds across reconnects in the process.
Fast rank turnover or data permission errors can leave coverage incomplete.
No volume scale is guessed. Startup uses consecutive stream bars only. The first
minute requires a full aligned minute and patterns may need longer warm-up.

Each completed ZIP contains focus_bars.jsonl alongside the original V5 reports.
Use connection_epoch and request_id together. A candle can span archive boundaries.
TRADES_5S preserves raw components. CLOSE_10S reports arrival lag. CHART_REVIEW
records the chart decision and completion clocks. REVIEW_BLOCKED, REVIEW_SUPERSEDED,
STALE_CLOSE, STALE_REVIEW, INVALID_BAR and IB_ERROR expose gaps.
The worker keeps the newest queued close. It discards reviews that finish
after the next close. A recoverable invalid bar leaves a gap and preserves
the subscription. A conflicting duplicate retires it. FRESH_BOOK_STUDY records the
first validated post-review book with an ask above the trigger and a bid
above the stop and a complete fresh sample. BOOK_WAIT_SAMPLE records an
otherwise eligible book while the last trade or volume is missing or stale.
This wait applies only to entry research. Protective exits continue on bids.
ASK_NOT_ABOVE_TRIGGER leaves the event eligible for a later
quote before expiry. STOP_ALREADY_BREACHED retires it. NO_FRESH_BOOK and SESSION_ENDED describe incomplete joins.
All rows have execution_allowed false. Historical replay remains separate.

Measure natural receipt delay, decision completion delay, missing slots and
post-trigger quote coverage before drawing conclusions. The rank study does not
certify selection, volume calibration, trading eligibility or a PAPER lifecycle.

Ross_V5_Summary.py reports separate arrival, review completion and book
delays for focus journals. Counts refer to observations, including repeated
waits. Empty or missing journals cannot establish a zero-trigger session.

## Integrated replay and progress on 21 December 2026

Use the repository's observation_windows module with the original ordered ZIPs,
ticker, contract ID and previous trading date. Include the window that contains
the subscription request. Look for FOCUS_STREAM_SIM in ross_tests.jsonl and
engine3_management.csv. The standalone historical replay remains unchanged.
The integrated replay rebuilds the traded bars and independently repeats the
detector and selection checks. Each event is an isolated one-share experiment.
Do not sum these results as a concurrent portfolio or treat them as broker fills.

| Priority | Implemented evidence | Still needed |
| --- | --- | --- |
| Float | Compare Finviz and StockAnalysis receipts with the existing Yahoo provider in external_evidence. | Confirm actual availability and identity. A comparison never upgrades selection. |
| Volume and RVOL | Cross-window replay checks the archived calibration, timing, share units and daily evidence. | Obtain valid natural calibration for each qualifying contract. |
| Catalyst | Capture RSS issuer assessments, IBKR title classifications and financing warnings. | Qualify an eligible natural event. |
| Timely recognition | Two five-second receipts form a ten-second interval. A confirmed idle interval can contribute coverage to a minute. | Measure natural acquisition and review delays. |
| Repeated triggers | Only current closes survive. Conflicting duplicates block the review. | Verify natural ABCD resets and duplicate suppression after reconnect. |
| Handoff | Synthetic bull flag, fresh quote, one-share SIM and later complete protective bid pass. | Reproduce with verified natural selection evidence. |
| Recovery | Reject retired subscription callbacks and block retries when inventory still shows protection. Allow fresh IDs after verified reconnect. | Verify the supervised disconnect scenario. |
| PAPER | No order authority. PAPER_READY and LIVE_READY remain NO. | Separate authorization and supervised broker lifecycle. |

## Combining finished intervals

Run Ross_V5_Summary.py with the session date (YYYYMMDD) after the final ZIP is
sealed. The V5 folder uses the US trading date, while the filename uses the
London time of the interval start. A UK midnight crossing changes the filename
date within the same session folder. Keep all partial ZIPs after a reconnect.

Identical ZIP bytes count once, regardless of filename. The summary compares
heartbeat timestamps within each run and lists missing or overlapping seconds
between the earliest and latest submitted window boundaries. It cannot detect
an omitted first or last window outside those bounds. Verify the expected
session endpoints separately. Sample counts and replay totals remain per
distinct archive. Never assume a heartbeat means the last trade was fresh.

Keep SPY and QQQ data separate from the ranked universe. For future research,
preserve the capture universe, selection times, source and per-field timestamps,
corporate actions and units alongside every observation. A ranking transition
is a change of coverage. Never fill that gap with a synthetic trade.

## Float verification

```mermaid
flowchart TD
    A[Ranked contract] --> B[Finviz]
    A --> C[StockAnalysis]
    B --> D[Record page or failure]
    C --> D
    D --> E[FloatProvider checks untried sources]
    E --> F[Yahoo via yfinance]
    F --> G[Compare shares and precision]
    D --> G
    G --> H[Agreement for review]
    G --> I[Conflict or insufficient evidence]
```

The observer keeps V5 page receipts. A failed Finviz request counts as an
attempt. The worker skips that provider and uses a temporary provider cache.
A match with only symbol-level Yahoo data remains NOMINAL_MATCH_ONLY.
Two validated pages may support AGREE_REVIEW_ONLY. Neither grants selection.
The worker records comparisons in external_evidence, replacing the earlier
focus build's separate Yahoo HTML comparison.

## News and corporate events

```mermaid
flowchart TD
    A[Top five with issuer identity] --> B[Fast RSS sources]
    B --> C{Unresolved issuer?}
    C -->|Yes| D[Extended feeds and issuer queries]
    C -->|No| E[Group duplicate stories]
    D --> E
    E --> F[Ross issuer event assessment and vetoes]
    A --> G[IBKR historical headlines]
    G --> H[Classify titles and flag dilution]
    H --> I[Link identical normalized headlines]
    F --> I
    I --> J[Archive evidence for review]
```

An IBKR title alone stays unqualified. Matching text links article IDs without
increasing the independent source count. A missing feed never proves an absence
of news. The corporate assessment applies the existing Ross policy to collected
stories. It does not provide a complete calendar or a new filings subscription.

Build on the capture computer using the full repository environment with
yfinance, requests and feedparser installed. Keep that checkout and interpreter
in place. The profile stores their paths locally and pins both bridge files.
Rebuild after updates. The offline self-test exercises both subprocesses without
contacting providers. It cannot validate internet access or data subscriptions.

Each connection uses separate float and news workers with 25-second deadlines.
Float runs once per captured contract per interval. News checks current leaders
at most once every 90 seconds. The first batch allows up to 15 seconds for
issuer and headline callbacks. No new jobs start in the last 28 seconds.
In observation.json, external_evidence records the request, result and scope.
RETURNED means the worker replied. Inspect individual states and provider
failures in Ross_V5_Summary.py. Counts include repeat observations. Late work
is marked INCOMPLETE_AT_SEAL and discarded. Neither lane can submit orders.

## Streaming and volume verification

```mermaid
flowchart TD
    A[Ranked IBKR contracts] --> B[Five-second trades]
    A --> C[Bid and ask updates]
    A --> D[Cumulative volume]
    B --> E[Ten-second candles]
    E --> F[One-minute and five-minute context]
    E --> G[Engine 2 setup review]
    F --> G
    D --> H[Compare with TWS and daily history]
    H --> I[Engine 1 volume and RVOL evidence]
    G --> J[Check trigger and quote timing]
    C --> J
    J --> K[Archive fresh book or wait reason]
    I --> L[Offline selection replay]
    K --> L
    L --> M[Engine 3 one-share simulation]
```

The diagram shows data dependencies. The live collector records observations.
Engine 3 runs in offline replay. Stock selection never gates independent chart capture.

Start the five subscriptions in rank order at about one per second. After 30
seconds without an advancing valid bar, retire the stream and allow a new
request after five seconds, subject to the shared pacing limit. Look for
STREAM_STALLED and CANCEL. A valid idle bar demonstrates transport progress.
A replacement subscription must warm up again. Count gaps as missing data.

For automatic comparisons select the display option only when the TWS
watchlist and daily RTH history show full shares. Keep the selected regions
visible and on the same issuer. Without display capture the existing local
comparison is required. Stable screen readings and a fresh native sample
can move a daily request forward. Allow one recheck per contract at least
90 seconds after a completed request, up to five per interval. A queued
request in volume_rechecks does not attest to a response or calibration.
Inspect volume_coverage and the per-observation volume and RVOL states.

Compare callback arrival from the end of each five-second interval, ten-second
bar delay, review completion and fresh book timing separately. Count benchmark
events separately from stocks, using symbol and contract identity. Reuse
the original dated raw receipts for other offline studies. Preserve the
scanner universe and rank changes. Coverage of the current leaders alone
cannot represent an unfiltered universe or long-horizon fundamentals.

## V6 startup and decision audit

Build from the full Windows checkout. Run the generated offline self-test
before reserving client 71. The research preflight uses the interpreter
that built V6. It checks yfinance, requests and feedparser with network
calls disabled. Read research_imports in observation.json. DEGRADED means
at least one check failed. Basic collection may still run, but external
coverage is incomplete. An import pass does not establish provider access.
Keep the SDK environment separate. Never restart an active V5 for this test.

The offline observation_windows command also writes engine3_decisions.csv.
Read the experiment, candidate timestamp and comparison state first. Direct
entries are diagnostics. Compare the three policies only within a MATCHED
group. A blank entry time on a rejected candidate is intentional. The
candidate time identifies the decision without inventing a fill. The
existing engine3_management.csv still shows one baseline per experiment.
See the decision record for formulas, limitations and transcript review.
