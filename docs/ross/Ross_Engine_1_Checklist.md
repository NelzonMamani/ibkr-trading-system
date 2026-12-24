# Engine 1 • Stock selection

23 December 2026 • P01 • PAPER research. Tick only with dated evidence.

## 01   Apply the frozen rules

Use the same thresholds for every review. Standard candidates rank first. A flexible watchlist decision grants no permission to place a PAPER order.

- [ ] **1.01 Top 50 universe** (Code) — Log rank, symbol, venue, contract and time. Count unique contracts.

- [ ] **1.02 Price** (Frozen) — Standard $1–20 inclusive. Allow up to $25 as the one exception.

- [ ] **1.03 Percentage gain** (Frozen) — Standard at least 10%. Allow 5% to under 10% as the one exception.

- [ ] **1.04 Relative volume** (Frozen) — Standard at least 5×. Allow 2× to under 5× as the one exception.

- [ ] **1.05 Float** (Frozen) — Standard at most 20M shares. Allow above 20M to 50M as the one exception.

- [ ] **1.06 Catalyst** (Frozen) — Prefer confirmed positive issuer news. Missing news may use the one exception.

- [ ] **1.07 Absolute volume** (Frozen) — Require 100,000 PRE or 1M regular hours. Track after-hours separately.

- [ ] **1.08 Reject hazards** (Code) — Keep adverse news, halts and trading restrictions outside the exception.

- [ ] **1.09 Count exceptions** (SIM) — Check exact cutoffs, then vary two pillars together and expect exclusion.

- [ ] **1.10 Build watchlist** (Code) — Keep up to 15 qualified names. Capture rank, exceptions and rejection reasons.

- [ ] **1.11 Choose focus** (Code) — Log automatic and accepted manual choices separately. Check up to five.

- [ ] **1.12 Send to Engine 2** (Pending) — Match time and contract through candle preparation and setup review.

Frozen means agreed policy. Code or SIM indicates partial evidence. Tick with a dated selection snapshot and the expected and actual decisions. Do not silently fill missing measurements.

Run / date • IDs • outcome • evidence • next change

## 02   Prove data arrived on time

The 32-window study contained 27,637 repeated focus observations. Those rows were unqualified at decision time. Repeated checks do not represent distinct companies.

- [ ] **1.13 Decode volume** (Replay) — 226,044 accepted RTVolume records. Count blank prices separately.

- [ ] **1.14 Check freshness** (Replay) — 2,625 eventual matches included only 194 contemporaneous matches within two seconds.

- [ ] **1.15 Compute RVOL** (Replay) — 140 contemporaneous ratio matches. Store numerator, ADV20 and both receipt times.

- [ ] **1.16 Check denominator** (Code) — Use only completed prior days. Flag split changes and missing history.

- [ ] **1.17 Refresh float** (Gap) — Store source, value and date by contract. Reuse cached values in Engine 1.

- [ ] **1.18 Resolve disagreement** (Gap) — 23,939 repeated comparisons. Test single-source and fallback average decisions by stock.

- [ ] **1.19 Read IBKR news** (Replay) — 165 article IDs observed. Verify publication time, issuer and arrival before decision.

- [ ] **1.20 Merge RSS alerts** (Gap) — Deduplicate headlines and retain warnings. Missing feeds must remain visible.

- [ ] **1.21 Trace unknowns** (Replay) — 16,435 uncalibrated and 11,202 stale or invalid rows. Log the first failed field.

- [ ] **1.22 Test flexibility** (Research) — Compare standard and single-exception groups by subsequent setups and net R.

- [ ] **1.23 Check rejected names** (Research) — Keep a sample of near misses to estimate missed opportunities.

- [ ] **1.24 Prevent leakage** (Pending) — Replay each decision using only data received by that instant.

For two positive float estimates, log absolute difference divided by their mean as a percentage. Count threshold crossings separately. No new averaging policy was enabled.

Run / date • IDs • outcome • evidence • next change

## 23 December 2026 • Simulated integration

1.12 • PASS for the offline focus join only. Five evaluated symbols retained separate contract paths. A signal outside the cycle’s evaluated list was excluded. The supervised broker check remains open. Evidence in tests/test_ross_paper_experiments.py.
