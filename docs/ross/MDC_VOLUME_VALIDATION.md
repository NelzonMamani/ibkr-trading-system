# Ross P01 MDC volume and RVOL validation

## What a passing build means

The builder runs an isolated synthetic check on the collector and Engine 1 packaged in FocusBars.zip before writing the launcher. It uses artificial TWS display frames and blocks network and child process calls. It never grants a real calibration, issues orders or changes readiness. The check is for trusted, freshly built project code only.

A live comparison requires either an independent local TWS comparison or the configured TWS display capture. The display path needs the full share count on the watchlist and the ticker, date and full volume of a completed regular-session daily bar. An abbreviated count or skipped display with no independent local comparison cannot establish share units. Do not infer units from a second calculation over the same IBKR ticks.

## Evidence in each archive

- Inspect observation.json for calibrations, display_state when present and volume_coverage. A count of records alone does not establish validity for another symbol, connection or trading day.
- In p01_evidence.jsonl, TWS_CALIBRATED requires the independent comparison to be available before or at the sample time and the native sample to match its scope. Keep the verified live count even if the daily denominator is unavailable.
- The daily ratio is current cumulative shares times 20 divided by the sum of 20 completed RTH TRADES daily volumes. Require all 20 whole-share volumes for VERIFIED. Engine 1 compares the integer numerator against five times the denominator at the 5x boundary. Raw ratios and fractional histories remain research evidence. A missing denominator leaves RVOL unknown. Matched-clock RVOL is a separate comparison.
- The quote timing diagnostic counts co-occurrence of fresh observations. It cannot measure calibration accuracy or order eligibility.

## Offline evidence from 21 December 2026

The 64 V5 archives for run abb86b0678 contained 128,814 evidence rows and no independent calibration records. Recomputing from their sampled quotes and context preserved the identities, timestamps, selected dates, raw totals, 65,182 raw ratios and volume and RVOL status values. All 371 complete daily requests passed the new request-basis and callback clock checks. None of these historical rows were promoted to verified shares or verified RVOL.

Of 288,000 top-five rank-seconds, 66,157 had a LIVE last trade, 21,084 of those also had a two-sided quote with both sides no more than two seconds old, and 13,207 also met volume timing checks. This historical count includes repeated observations. It does not assess the updated V6 collector.
