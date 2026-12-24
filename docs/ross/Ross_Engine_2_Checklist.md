# Engine 2 • Setup recognition

23 December 2026 • P01 • PAPER research. Tick only with dated evidence.

## 01   Recognise and hand off

Engine 2 evaluates setups. A recognised shape, a new crossing, a usable quote and an approved order are four different events.

- [ ] **2.01 Accept focus** (Code) — Record source, rank, contract and time for each of the five names.

- [ ] **2.02 Warm history** (Code) — Prepare ranks six and seven before rotation. Verify the last completed minute.

- [ ] **2.03 Build candles** (Replay) — Aggregate five-second trades into 10s, 1m and 5m bars. Do not fill missing trades.

- [ ] **2.04 Choose timeframe** (Code) — Use 1m as primary, 10s for early refinement and 5m for context.

- [ ] **2.05 Check continuity** (Replay) — 6,984 reviews and 1,612 blocked. Separate incomplete, recovering and idle streams.

- [ ] **2.06 Separate history** (Code) — Historical preparation must never fire an executable signal.

- [ ] **2.07 Detect new crossing** (Replay) — Six natural stock triggers across five families. Four arrived within one second.

- [ ] **2.08 Prevent duplicate** (Pending) — Replay the same close on a replacement stream. Expect one trigger.

- [ ] **2.09 Rearm ABCD** (Gap) — Test failure, a fresh base and another crossing with a new setup ID.

- [ ] **2.10 Validate quote** (Replay) — Five usable books. Record bid, ask, time, spread and trigger latency.

- [ ] **2.11 Apply selection** (Gap) — All five stopped at missing qualification evidence. No PAPER fill inferred.

- [ ] **2.12 Evaluate prediction** (Research) — Freeze direction and horizon before the trigger. Compare to later prices.

Track by contract, family, timeframe and close. Separate historical positives, natural triggers, blocked decisions and accepted orders. Compare the same eligible sample across exit policies.

Run / date • IDs • outcome • evidence • next change

## 02   Family checks   /   1–9

Trigger means a natural stock event was observed. Seen means a positive review only. Pending means further evidence is needed. None of these labels establishes profitability.

- [ ] **2.13 Gap and go** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.14 Opening range break** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.15 First pullback** (Seen) — Positive review. Confirm the next fresh crossing on a new session.

- [ ] **2.16 Micro pullback** (Trigger) — RETO. Verify the 10s impulse and pullback.

- [ ] **2.17 Bull flag** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.18 Key level break** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.19 ABCD** (Trigger) — EHGO. Test a fresh base after invalidation.

- [ ] **2.20 Cup and handle** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.21 Momentum reclaim** (Seen) — Positive review. Confirm the next fresh crossing on a new session.

For each family, record unique setups, first crossings, quote coverage, trades, stop hits, target hits and timeouts. Compare results by session. Keep SPY and QQQ separate from stocks.

Run / date • IDs • outcome • evidence • next change

## 03   Family checks   /   10–18

Trigger means a natural stock event was observed. Seen means a positive review only. Pending means further evidence is needed. None of these labels establishes profitability.

- [ ] **2.22 Premarket high break** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.23 Halt resume** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.24 Parabolic exhaustion** (Seen) — Treat exhaustion as a risk warning. Do not count it as a long entry.

- [ ] **2.25 Gap fill** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.26 Gap continuation** (Pending) — Check the alias before counting distinct setups.

- [ ] **2.27 Opening drive** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.28 Opening fakeout** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.29 Consolidation break** (Trigger) — HTCR twice. Separate the missing book from the usable one.

- [ ] **2.30 Flat top break** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

For each family, record unique setups, first crossings, quote coverage, trades, stop hits, target hits and timeouts. Compare results by session. Keep SPY and QQQ separate from stocks.

Run / date • IDs • outcome • evidence • next change

## 04   Family checks   /   19–27

Trigger means a natural stock event was observed. Seen means a positive review only. Pending means further evidence is needed. None of these labels establishes profitability.

- [ ] **2.31 Ascending triangle** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.32 Pennant** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.33 Range break** (Seen) — Positive review. Confirm the next fresh crossing on a new session.

- [ ] **2.34 High of day break** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.35 EMA pullback** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.36 VWAP pullback** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.37 Three-bar pullback** (Trigger) — HTCR. Check three completed bars and the next high.

- [ ] **2.38 Stair-step trend** (Pending) — Review a positive and a near miss. Record the trigger level and invalidation.

- [ ] **2.39 Second pullback** (Trigger) — HTCR. Separate the second base from the first.

For each family, record unique setups, first crossings, quote coverage, trades, stop hits, target hits and timeouts. Compare results by session. Keep SPY and QQQ separate from stocks.

Run / date • IDs • outcome • evidence • next change

## 23 December 2026 • Simulated integration

2.10–2.11 • PASS for the offline signal handoff. Interleaved quotes stayed separate. Duplicate, explicitly unready and unbound signals did not add matched trades. This does not verify natural setup recognition or selection eligibility. Evidence in tests/test_ross_paper_experiments.py.
