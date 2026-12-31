# Ross continuous READ_ONLY observation

This adds a local client 73 process to the original IBKR system. An already-running MDC keeps client 71. Each process owns its connection. This launcher cannot enable order entry. It uses the original Core at commit `b9732ca547e45178a352e07a86671b4c2d93421a` from local Git history, in a temporary directory, with its own environment, evidence and state. No branch switch, account storage in arguments or change to Engine 3 is required.

## Start

Use Windows PowerShell from the repository root with the approved project interpreter active, Git history available, Python 3.12 and timezone data installed. The original validator supports its legacy and modern SDK profiles. The terminal must support a hidden prompt.

1. Use desktop TWS logged into the **paper** account. Visually confirm the socket API is enabled, port 7497 is local, **Read-Only API is on**, and no other Ross runtime or order-enabled operator is active. Reserve client 73 for this process.
2. Keep MDC running separately on client 71. Check both tools have market data capacity. Core preparation can request the top 50 outside normal hours. Normal scanning is configured for 15 and the focus list for five.
3. With the verified code present, run the command below. After LOCAL_CHECK_OK, enter READONLY and the exact paper account ID at the hidden prompt. Never enter a password. The launcher can establish the account match only after connecting.

```powershell
python -I -B .\scripts\ross_readonly73\ross73.py --continuous
```

The offline storage check opens a separate private SQLite database and inserts a run before the first connection. The worker uses the fixed label `RossReadOnly73` for local database metadata. It still verifies the actual PAPER account against TWS.

Look for CONNECTED and the first Saved line. A connection alone does not demonstrate live data. Leave the terminal open, Windows awake and TWS authenticated. Use **Ctrl+C once** in the client 73 terminal to stop gracefully. Wait for Collection ended. A STOP file inside the printed run folder also requests shutdown. If display or data limits affect MDC, stop client 73 first. TWS may require sign-in again after a restart.

## Evidence

- Every 15 minutes by UTC clock, the observer seals a segment containing its own typed events and a coverage summary. These include scanner rows, quote and size callbacks, history, available selection and strategy evidence, heartbeat and lifecycle events. Empty and stale data can occur in any session. An overnight label identifies a time window only. There is no guarantee of an overnight venue subscription or executable prices.
- Four-hour UTC blocks and the final partial block go to `$HOME\RossReadOnly73\Uploads_4h`. Each ZIP has a SHA-256 manifest and nested segment ZIPs. Windows are based on flush time. Use event timestamps for replay. A transport break can leave a gap. Each worker has a separate sequence. Pending lines are deferred until complete.
- Completed individual MDC segments, when available, are reviewed locally about once a minute. Look for `mdc/` in a later segment. The last MDC segment may finish after client 73 stops. Keep MDC's own files too. [Selection and expansion reports](../../research/ross_selection/README.md) are measured after each window. They cannot change trading or historical outcomes.
- The run folder under `$HOME\RossReadOnly73` includes local private state, logs and earlier 15-minute ZIPs. **Do not upload the run folder, local caches, logs, database or credentials.** Use only the completed upload ZIPs for private analysis. Do not commit any recordings to GitHub. An abrupt shutdown can leave the last interval only in the private event journal.
- Once every four hours the process closes its Core worker and starts another after a clean shutdown. Brief gaps are possible. Only verified transport losses allow a new connection, with 30 seconds to five minutes of backoff. The next worker repeats the same account, mode and endpoint checks. Account mismatch, mutation attempt, unsafe shutdown, authority change, market data capacity error or busy client ID stops the observer. It also stops for low free disk space (2 GiB) or an uncovered calendar date. The supplied calendar ends on 29 January 2027.

## Diagnostics

Without a switch the launcher checks the local checkout and SDK without a broker connection. The original `--observe` remains a short, time-limited premarket or regular-session check. The separate `--paper-check` option only runs the existing offline preflight. There is no broker write mode. An offline pass or a completed observation cannot grant PAPER release.

```powershell
python -I -B .\scripts\ross_readonly73\ross73.py
python -I -B .\tests\test_ross73_collection.py
python -I -B .\scripts\ross_readonly73\safety_tests.py
```

The test programs use synthetic inputs and stand-ins. They do not test local TWS authentication, overnight availability, or concurrent capacity. The current repository process census recognises active continuous and short client 73 sessions. Other checkouts may use older guards. Never launch an order-enabled operator concurrently.

## Engine 1 daily RVOL in continuous mode

The launcher verifies the archived Core revision and the daily RVOL module digest. Look for `ROSS73_DAILY_V1` after the offline check. The calculation is enabled only in this guarded READ_ONLY worker. It has no authority to clear the strict Ross Focus, PAPER or execution checks.

For the measured 9.81.1.post1 profile, use type 1 live tickSize 8 in shares divided by the mean share volume of the previous 20 completed New York regular sessions. There is no time-of-day multiplier in this metric. The 1-day TRADES request now records use_rth. A missing flag, non-RTH request, incomplete window or rejected end cannot supply the native denominator. Cumulative observations are scoped to a worker, New York date, symbol and contract. A last valid value can inform the watchlist. Never infer a fresh executable quote from it.

The measured historical feed returned whole lots with the fractional lot removed. The estimate uses a 100-share interval per daily bar. An earlier matching share average in the private sealed MDC review cache can narrow the estimate. An inconsistent average, an unsupported SDK or an interval spanning the 2x or 5x boundary gives unknown. Confirm volume settings again after any TWS or SDK change. A configuration change without independent evidence can invalidate the measured profile.

The selection event retains the original batch timestamp in asof. Use rvol_calculated_utc for the actual calculation time. The numerator is rvol_cumulative and the age at calculation is rvol_age_s. avg_volume_20d and adv20_lower bound the denominator in shares. rvol and rvol_upper bound the ratio. rvol_source identifies the evidence. rvol_band uses STANDARD, FLEXIBLE, BELOW or UNKNOWN. rvol_execution_usable is always false for the observation. The raw strict authority receipts remain separate. No raw ZIPs or local databases belong in Git.

## Stock selection and entry review

For a temporary Git archive include all three directories together from the same revision
(`scripts/ross_readonly73`, `research/ross_selection`, `research/ross_entry`). Run the launcher from the repository root as above. Look for `ROSS73_ENTRY` before confirming the connection.

- Each native client 73 selection in the sealed events file gets an advisory `engine1_review` (MATCH, REJECT or UNKNOWN). It uses the flexible rule with at most one soft pillar. A missing contract, old batch or unusable percentage change gives UNKNOWN. Only the two calibrated daily volume sources supply RVOL. A match does not certify a news source, change scanner ranking or authorize trading.
- The background worker reads completed client 71 windows independently. In each eligible MDC folder, `entry_health.json` counts contracts, books, observations and supported pairs. INCOMPATIBLE means the optional analysis failed. Raw-only windows still produce coverage alone.
- `entry_evidence.csv` uses the [entry research rules](../../research/ross_entry/README.md). The decision time (`at`) and optional later receipt are UTC microseconds. The first qualifying quote is tested separately at 500 ms with extra 2¢ per side. Paired candidates and comparison observations are distinguished. A supported pair is neither a fill nor a profit. Each window starts with fresh detector state.

These reports run after capture. No client 73 price callback substitutes for a source-stamped client 71 book. If MDC is absent the native recording continues without entry reports. No additional market requests, order route or change to trade management is introduced.
