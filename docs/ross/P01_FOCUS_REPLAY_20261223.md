# Ross P01 decision review, 23 December 2026

## Reproduce offline

Run from the repository root. Place one session's read-only window archives or collector bundles in a directory. Supply the preceding completed exchange date and a new output filename.

```powershell
python -m tools.ross.focus_decisions RECORDING_DIRECTORY 20261222 decision_review.csv
```

The tool verifies the collector bundle manifest and reads each byte-identical ZIP once. Conflicting windows require investigation. Keep the CSV private. The command can fail after writing a partial file. Use only a completed run. Separate management exports do not supply quotes or missing candles.

## Acceptance evidence

32 windows contained 27,637 top-five selection rows. Repeated samples of the same stock are correlated. The original four qualification fields were unknown in every row.

- Float comparison flagged 23,939 disagreements. Earlier archives did not record the local cache lookup clock. The build change records this independently of provider acquisition.
- No accepted volume calibration was present. Native and RT cumulative fields agreed within the research comparison window on 194 decisions. 13,663 raw prior-20-session ratios could be computed. 140 of those had a contemporaneous match. These comparisons do not verify unit equivalence.
- 8,500 rows linked to fresh issuer headlines. Issuer links and partial RSS searches cannot establish a qualifying event by themselves.
- Of 1,612 blocked chart reviews, the model recovered 1,006 sets of frames by delaying slightly early callbacks until after the expected close. Another 25 had historical context only. 424 were incomplete and 157 had no trades. A timer cannot prove exchange finality. Validate wall-clock behaviour on a new capture.
- Six natural chart events produced five fresh-book studies. One had no usable book. In the isolated multi-window handoff replay, the five matched quotes were rejected at selection. Repeated exit policies on one event are a single opportunity. Every priced outcome had coverage gaps.

## Release boundary

These changes grant no order authority. Keep the original selection requirements, receipt checks and supervision. Before enabling a supervised PAPER test, verify the rebuilt Windows collector, provider evidence and unit calibration, confirm continuous protection through subscription changes, and demonstrate recovery of missing and conflicting broker receipts. Check the complete one-share lifecycle independently. No profitability conclusion can be drawn from these samples.
