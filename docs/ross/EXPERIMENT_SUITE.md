# Ross offline experiment suite

Run from the repository root in a dedicated Python environment. The suite reads original collector ZIPs and coverage bundles, blocks broker and network activity, and creates a new local report directory. It never grants order permission. Keep recordings, symbol-level evidence and model snapshots outside Git.

## Windows PowerShell

Use a directory containing only completed recording ZIPs. Enter a UTC evaluation date with earlier training history. The example uses four consecutive six-hour evaluation periods. The first interval needs earlier training history.

```powershell
$ErrorActionPreference = 'Stop'
$env:RUN_MODE = 'SIM'
$env:EXECUTION_ENABLED = 'false'
$env:PYTHONPATH = 'src;.'
python -m pip install -r requirements.txt
if ($LASTEXITCODE) { throw 'Dependency installation failed' }
$inputDir = Join-Path $HOME 'RossObservationEvidence\P01_Samples'
$out = Join-Path $HOME ('RossResearch\Study_' + (Get-Date -Format yyyyMMdd_HHmmss))
$day = Read-Host 'UTC evaluation date (yyyy-MM-dd)'
$start = [DateTimeOffset]::ParseExact($day + ' +00:00', 'yyyy-MM-dd zzz', [Globalization.CultureInfo]::InvariantCulture)
$bounds = @(0,6,12,18,24 | ForEach-Object { $start.AddHours($_).ToUnixTimeSeconds() })
python -m tools.ross.experiment_suite $inputDir --output $out --bounds @bounds
if ($LASTEXITCODE) { throw 'Replay failed' }
Get-Content (Join-Path $out 'summary.json') -Raw | ConvertFrom-Json | Select-Object archives,detailed,families,entry_value
```

## Reading the output

- `inventory.json` lists the deduplicated archive hashes and whether detailed streams were present. A missing detailed stream breaks continuity.
- `summary.json` contains entry and exit comparisons, missing results, timing, delay and spread diagnostics, forecast scores and sensitivity to individual winners and symbols.
- `snapshots.json` contains chronological predictions, refits for subsequent research, the 1R checkpoint and the separate exit-value trials. Keep the last refits away from their own training period. The command recomputes from original evidence.
- The full descriptive ledger uses the supplied archive span. Forecast folds use the given boundaries. The clock model scores the UTC day of the last interval start up to its end. The five-question and sniper forecast summaries use the last interval.
- Every amount is cents per hypothetical share summed across observations. Net deducts one additional cent per round trip and stress deducts two. Simulated entries use the ask and exits use observed bids capped at the target. A stop can overshoot. Real fills, market impact and portfolio concurrency are unverified.
- The paired view includes only mutually resolved outcomes. Its sample is conditional on both strategies entering. The cohort view also shows independent attempts and missing receipts. Neither view treats missing exits as flat trades.
- A is the completed red pullback, B adds support and displayed size, C requires a bid-confirmed conventional breakout. ROSS uses a recorded print and next eligible ask. D and E use that same entry with immediate failure protection and adaptive trailing. Clock trials use only receipts available at seconds 7, 8 and 9. Delayed entry stress abandons a quote more than a quarter of initial risk above the original ask.
- The other families are isolated ten-second research definitions, not production pattern certification. EMA uses a short local history. Overlapping families share weight by contract and time. The management and entry-value studies use a fixed family priority. Do not sum across cohorts.
- Chronological fitting purges 33 seconds before the split. Only resolved labels train the models. Sparse family forecasts explicitly fall back to a shared estimator or abstain. The 1R checkpoint model can only inform subsequent decisions. It is never an entry feature.
- Entry value fits regularized expected net cents. Hold value separately estimates remaining return versus a delayed exit at 1R, in units of original risk. It requests an early exit only below minus 0.1R. These are experimental comparisons, not execution logic.

## Comparing supervised shadow policies

The shadow_exits section uses the existing bid grid and protection experiments at 30, 60 and 120 seconds. Each policy is paired against its own fixed 2R control for the same family, instrument, entry and horizon. Targets use original entry ask and structural stop. Breakout failure requires an entry at or above the breakout reference. Other cases are marked unavailable. A break in stream identity or a gap over two seconds ends the path. No later quote can repair that gap.

Each output directory has a local Git ignore rule. Keep the entire directory private even when copying individual files. Never stage input ZIPs, journals, snapshots or scorecards.

The matched_horizons section compares only attempts with observed outcomes under all three time limits. Compare the same policy across horizons before interpreting any change in profitability. A positive result depends on the leading symbol if the corresponding without_best_ticker result is negative.
