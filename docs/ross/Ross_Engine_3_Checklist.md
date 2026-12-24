# Engine 3 • Active trade management

23 December 2026 • P01 • PAPER research. Tick only with dated evidence.

## 01   Buy and protect one share

The current release accepts one supervised standalone ABCD attempt. A simulated entry and exit have been demonstrated. The complete IBKR PAPER round trip remains open.

- [ ] **3.01 Receive trigger** (Replay) — Five of six natural triggers had a usable book. None passed all selection checks.

- [ ] **3.02 Verify account** (Code) — Confirm PAPER, MICRO, expected account and operator approval before dispatch.

- [ ] **3.03 Validate entry** (SIM) — Reject an expired quote or ask above the limit.

- [ ] **3.04 Validate spread** (SIM) — Block entry when the bid is at or below the planned protective stop.

- [ ] **3.05 Size the order** (Code) — Check one share, available cash and fees.

- [ ] **3.06 Respect ownership** (Code) — Block occupied contracts. Verify unrelated holdings remain unchanged.

- [ ] **3.07 Buy by limit** (Pending) — Join the decision and submitted order to an IBKR buy execution.

- [ ] **3.08 Confirm fill** (Pending) — Record quantity, price and unique execution ID. Submission alone is insufficient.

- [ ] **3.09 Set initial risk** (SIM) — For a long trade, 1R equals fill minus initial stop. Reject zero or negative risk.

- [ ] **3.10 Confirm protection** (Pending) — Match active broker stop, side, quantity and contract to the filled share.

- [ ] **3.11 Avoid duplicates** (Code) — Replay a repeated acknowledgement. Check the order count stays at one.

- [ ] **3.12 Recover rejection** (Pending) — Prove a rejected order leaves no position or unintended retry.

Keep three grades separate. Code means a mechanism exists. SIM and Replay show offline behaviour. Tick the PAPER check only after reviewing the broker evidence.

Run / date • IDs • outcome • evidence • next change

## 02   Hold, trail and exit

32 unique windows yielded 102 stock simulations after removing 64 SPY and QQQ controls. Of the stocks, 100 had gaps and two were incomplete. These counts describe mechanics only.

- [ ] **3.13 Hold above stop** (SIM) — Check no sell precedes a valid exit signal.

- [ ] **3.14 Protect downside** (Replay) — 63 fixed 2R simulations hit a sampled stop. Measure fill shortfall against the stop.

- [ ] **3.15 Take 2R** (Replay) — Seven stock paths reached the bid target. Verify the separate ABCD close rule in PAPER.

- [ ] **3.16 Take 3R** (Replay) — Five reached 3R. The test keeps the original stop and waits past 2R.

- [ ] **3.17 Move to breakeven** (Replay) — After +1R, raise the stop to entry. Eight breakeven exits appeared.

- [ ] **3.18 Trail by 1R** (Replay) — 14 trailing exits appeared. Test ratchet direction and giveback from peak.

- [ ] **3.19 React to spread** (Replay) — One early spread exit appeared. Check both quotes were independent.

- [ ] **3.20 Exit on time** (Replay) — 30 fixed 2R timeouts. Use the first eligible bid after the deadline.

- [ ] **3.21 Detect failed break** (Research) — Separate a close below trigger from a temporary wick. Record next bid.

- [ ] **3.22 Compare timeframes** (Gap) — Run 1m and 5m reversal exits independently. Log which closed first.

- [ ] **3.23 Assess exhaustion** (Research) — Compare red volume and topping tails with the same unmodified entry.

- [ ] **3.24 Optimise trailing** (Gap) — Compare returns after costs and peak giveback on unseen complete sessions.

The direct SIM uses a synthetic stop around 1% from entry. Use identical entry and stop for each policy. The first bid at +2R is a research rule. It does not prove a broker sale.

Run / date • IDs • outcome • evidence • next change

## 03   Verify the sale and learn

Run all shadow policies on each eligible opportunity. The PAPER journal is local. Link its run, cycle, symbol, contract and order IDs to the recording before grading.

- [ ] **3.25 Sell the share** (Pending) — Confirm a sell execution against the bot’s buy and the intended exit reason.

- [ ] **3.26 Verify flat** (Pending) — Require fresh zero position and no remaining owned orders, including the stop.

- [ ] **3.27 Reconcile fees** (Pending) — Join commissions by execution ID. Report gross and net R separately.

- [ ] **3.28 Handle partial fills** (Research) — Use a multi-share simulation. Never infer partial-fill handling from one share.

- [ ] **3.29 Survive stop race** (Pending) — Simulate stop fill while exit is pending. Check for an unintended short.

- [ ] **3.30 Detect lost receipt** (Code) — Withhold confirmation. Keep exposure unresolved until fresh broker truth.

- [ ] **3.31 Recover connection** (Pending) — Disconnect during protection and confirm the original stop after reconnect.

- [ ] **3.32 Restart pending exit** (Pending) — Rebuild quantity and outstanding orders before any retry.

- [ ] **3.33 Control re-entry** (Gap) — Require a fresh setup, confirmed flat and a new release. No automatic repeat.

- [ ] **3.34 Record the run** (SIM) — Check START, selections, signals, risk, management and END. Reject missing END.

- [ ] **3.35 Compare five exits** (SIM) — Five synthetic stocks exercised five policies each. Zero clean stock pairs in replay.

- [ ] **3.36 Grade forecasts** (Gap) — Freeze probability and horizon before entry. Score on later data against a base rate.

Do not mark a losing trade as a software failure just because it lost. Record the expected rule, observed action and first divergence. Exclude stale, incomplete and disconnected paths from policy comparisons.

Run / date • IDs • outcome • evidence • next change

## 23 December 2026 • Simulated integration

3.34–3.35 • PASS for the offline journal lifecycle and five-policy comparison. Five interleaved synthetic stock paths yielded 25 policy outcomes. A separate test used the IBKR adapter callback methods with synthetic values. The writer stopped after both normal and exceptional exits. An interrupted journal could not produce a scored report. Evidence in tests/test_ross_paper_experiments.py. Broker fills and uninterrupted real-market comparisons remain unverified.
