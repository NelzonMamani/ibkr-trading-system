# Ross offline experiment suite

Run from the repository root in a dedicated Python environment. The suite reads original collector ZIPs and coverage bundles, blocks broker and network activity, and creates a new local report directory. It never grants order permission. Keep recordings, symbol-level evidence and model snapshots outside Git.

## Windows PowerShell

Use a directory containing only completed recording ZIPs. The example boundaries reproduce the December 23–24, 2026 study in UTC. For new sessions include additional increasing Unix timestamps covering the evaluation periods. The first interval needs earlier training history.

```powershell
$ErrorActionPreference = 'Stop'
$env:RUN_MODE = 'SIM'
$env:EXECUTION_ENABLED = 'false'
$env:PYTHONPATH = 'src;.'
python -m pip install -r requirements.txt -r requirements-dev.txt
if ($LASTEXITCODE) { throw 'Dependency installation failed' }
$inputDir = Join-Path $HOME 'RossObservationEvidence\P01_Samples'
$out = Join-Path $HOME ('RossResearch\Study_' + (Get-Date -Format yyyyMMdd_HHmmss))
python -m tools.ross.experiment_suite $inputDir --output $out `
    --bounds 1798030800 1798038000 1798048800 1798070400 1798124400 1798129800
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

## December 24 research record

236 unique archives, 172 detailed and 64 sampled-only. There were 695 developing clock windows and 1,180 family observations across 1,100 contract/time events. Repeated exploration on the same dates limits generalization. No rule qualified for automatic deployment.

| Comparison | Matched | Baseline net cents | Alternative net cents |
| --- | ---: | ---: | ---: |
| Red close versus second 7 | 142 | -334 | -516 |
| Red close versus second 8 | 142 | -342 | -473 |
| Red close versus second 9 | 162 | -376 | -467 |
| Conventional versus red close, both entered | 37 | -27 | 34 |
| Conventional versus immediate failure exit | 49 | -62 | -154 |
| Conventional versus adaptive trail | 49 | -62 | -109 |
| Fixed versus forecast protection | 506 | -1108 | -1214 |
| Fixed versus hold-value exit at 250 ms after 1R | 85 | 597 | 488 |

The 37 paired entries select stocks that subsequently broke out. Across all 353 measurable red-close entries the result was -892 cents. Never use a subsequent breakout to filter an earlier signal. The 85 checkpoint outcomes are similarly conditional on already reaching 1R. They do not measure whole-strategy profit.

The pre-entry full-feature 3R Brier score was 0.03420 across 505 events. The blended score was 0.03457. At the 1R checkpoint, a separate model scored 0.16316 against 0.17789 for the training rate over 84 events. Lower is better within a cohort. The checkpoint improved in three of five periods. The entry-value rule selected 14 events, eight measured and six missing. Those eight lost 29 cents net. Retain the fixed benchmark, test on new dates before retuning and require a separate supervised PAPER lifecycle check.
