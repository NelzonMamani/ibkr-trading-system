# Ross market replay

Run from the repository root in a separate PowerShell terminal with the project's Python environment. Use completed MDC ZIPs copied away from the active recorder. No TWS session or account is needed. Use a separate local directory for research and leave CPU and memory available for collection. Run later if the machine is busy.

```powershell
$folder = Join-Path $HOME 'RossReplay'
New-Item -ItemType Directory -Force -Path $folder | Out-Null
$db = Join-Path $folder 'experiments.sqlite3'
$files = @(Get-ChildItem -LiteralPath "$folder\20261223" -Filter '*.zip' -File | ForEach-Object { $_.FullName })
python -m tools.ross.market_replay --database $db --previous-session 20261222 --label baseline @files
python -m tools.ross.market_replay --database $db --list
```

Replace the dates and use the previous US trading session, accounting for weekends and holidays. Supply one New York date per run. Individual recordings and coverage bundles are accepted. Use the full ID printed by the command to export.

```powershell
python -m tools.ross.market_replay --database $db --export RUN_ID --output "$folder\baseline.json"
```

Repeat with the same files and a different code revision as the label. Compare event IDs, decision times, selection status, entry quotes, coverage, then exit results on matching opportunities. Keep different versions separate. The ledger hashes the label and complete report including ordered recording digests. Identical reruns reuse an ID. Exports require a new filename. Raw recordings and the database stay local.

## What the experiment measures

* The dedicated CLI sets SIM flags and blocks Python socket and process launches before importing strategy modules. Run as a separate process. The audit hook is a guard against accidental use, not an OS sandbox.
* Recorded ranks determine which symbols are available. Engine 1 rechecks the top five with frozen evidence. Missing inputs remain visible. This cannot reconstruct previously unrecorded stocks or rerank a full market.
* Engine 2 consumes raw 5-second trade bars in receipt order. It reviews traded closes with a focus observation at most two seconds old. A callback up to 150 ms early is held until just after close. Gaps over one second between windows and connection changes reset continuity. Replay starts cold. Missing minutes remain missing.
* Time advances by timestamps without waiting. Engine 3 evaluates each regenerated signal against the first qualifying recorded book from decision until ten seconds after bar close. A second pass supplies later quotes for exit comparisons. No timestamp interpolation or broker fills. Risk-off reviews are skipped. Signals with missing selection evidence remain research examples.
* Inspect rows, diagnostics, counts and setup_scorecard. Exit alternatives share the same entry and run as independent simulations over 30, 60 and 120 seconds. A gap in sampled quotes and a gap in bid callbacks are separate measurements. Compare complete paths separately. Gross cents exclude costs. Multiple alternatives on one signal represent one opportunity.
* The worker loads compressed windows in memory. It never schedules itself or changes active rules. Supervised PAPER order submission, protection and reconciliation require separate verification.

## Optional continuous research worker

After setting the paths above, start this in a separate terminal only when wanted.

```powershell
python -m tools.ross.market_replay --database $db --previous-session 20261222 --label opening-v1 --watch "$folder\20261223" --interval 60
```

Publish completed ZIPs to this dedicated folder by atomic rename. The worker waits for two matching scans of filenames, sizes and modification times. It retries unreadable ZIPs and reruns the whole session after changes to preserve candle context across rotations. Keep one session per directory. Restarting recomputes the initial snapshot. Identical results reuse the same ledger ID. Stop with Ctrl+C. No task is registered at startup.

The opening probe measures time to the first validated bid after entry. It keeps the original entry clock through verified same-epoch SIM subscription replacements. A bid that reaches the breakout level and then falls below it at two distinct consecutive timestamps within ten seconds indicates a potential failed breakout. A recovery clears the pending warning. Initial stop and 2R target take priority. A gap over two seconds disqualifies confirmation. A below-trigger entry or an ask crossing without a supporting bid is separately classified. The first-second flag measures callback arrival only. It cannot establish continuous two-sided liquidity.

Compare each row's opening result with callback_horizons and inspect opening_summary for missing data. The probe is separate from the original FAILED_BREAK baseline. Its hypothetical exit bids do not send orders or change stops. Replacement counts are measured over the monitored portion of the 150-second study.
