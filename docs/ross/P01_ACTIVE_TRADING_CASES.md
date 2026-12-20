# Ross P01 active trading cases

These are offline regression scenarios derived from the [supplied trading recap](https://www.youtube.com/watch?v=j9qxdyQHJgs). The recap describes Webull. It establishes no IBKR order limit or fill guarantee. Quantities below are synthetic fixture inputs.

## Cases under test

- **TKLF, 2:00–3:17.** A 2,519-share buy is rejected. Disarm the symbol, retain the reservation until execution history and a verified flat snapshot agree, then release it without a realized trade. Do not split the request or infer another symbol's limit. A new attempt requires fresh eligibility, price, sizing and authorization.
- **JUNS, 4:04–5:01.** A 2,400-share limit buy at $2.70 receives 1,000 shares at $2.62. Retain the other 1,400 as pending until confirmed cancellation. Confirm protection on the actual inventory. In the fixture, selling 1,000 at $3.14 yields $520 before costs. Replayed executions must have no effect. A conflicting late execution freezes the record for reconciliation.
- **OMSW, 5:15–5:41.** A leader can attract attention with missing news or excess float. Manual monitoring and registry recognition remain separate from risk approval. Do not infer a verified catalyst from a scanner alert.

## Remaining broker lifecycle tests

| Event | Required evidence and response |
|---|---|
| Submit acknowledgement lost | Reconcile order identity, open orders, executions and positions before retry. Keep cash reserved while ambiguous. |
| Partial buy followed by another fill during cancel | Recompute net shares after every execution, reconcile stop coverage and cancel only the remaining quantity. |
| Exit rejected or partially filled | Keep ownership of the remainder. Reconcile outstanding exits and protective orders before any replacement. |
| Stop fills during manual exit or modification | Account for both execution streams and prevent a sell beyond remaining bot-owned shares. |
| Halt, stale feed or disconnection while exposed | Block additions, surface protection gaps and verify working orders on reconnect. A missing callback is not a cancellation. |
| Restart with multiple workers | Join by account, contract, strategy, order and execution identity. Quarantine external holdings, unresolved corrections and duplicate callbacks. |
| Execution bust or delayed fee after flat | Reopen reconciliation and recompute cash, realized P&L and the daily lock before allowing re-entry. |
| Multiple simultaneous alerts | Preserve ranking order, share one account budget and reject duplicate exposure on the same contract. |

## Simulation integration

Pass an already connected native read-only data client as `native_client` to `CoreOrchestrator.configure_ross_sim`. The host still owns subscriptions and supplies ranked or pinned scanner rows with verified volume evidence, request ID and an aware decision time. Advance while the request is active. The session checks the original client and connection epoch and reads the native first complete snapshot. Leave replay quotes and archived receipts empty in this mode. No connection, order submission or new subscription starts here.

For a watched contract set `RossSimFrame.family_terms[stock]` to `None` for recognition or a tuple of family, expiry epoch, limit cents and shares. The history provider must handle 1m, 10s and 5m requests. Inspect `session.observations` for the registry results. First Pullback, Bull Flag and Consolidation Breakout have explicit completed-bar SIM routes. They require a close above the trigger, rising volume over the preceding bar, intact stop, current ask, arming and risk approval. These are conservative SIM assumptions for evaluation. Micro Pullback retains its separate preparation and confirmation. Additional routes use the trigger checks described below. A detected risk-off signal blocks new entries in the monitored frame.

## Additional setup routes

The SIM host may supply a dictionary of family names to (expiry, limit cents, shares) per contract in preference order. Once one setup goes to risk, the same observation cannot try another family to evade a rejection. A pending Micro Pullback has priority.

The history callback can append a LevelSet and an optional structure context dictionary to the existing contract, session, observation time and candle mapping. Use same-contract measurements available at that observation. Supply verified prior close, completed premarket reference and opening range when needed. The SIM session derives spread and RVOL context from the current scanner evidence.

- ORB, Key Level Break, ABCD, Cup Handle, Momentum Reclaim, Premarket High Break, Opening Drive, Flat Top Breakout, Ascending Triangle, Pennant, Range Break, HOD Break, EMA Pullback, VWAP Pullback, Three Bar Pullback, Stair Step and Second Pullback use their existing trigger evaluators and the policy's execution timeframe. Require FIRED, a completed close above the level, higher volume than the preceding execution candle, an intact stop and exact cent prices.
- Gap and Go and its Gap Continuation alias share the offline PMH measurement. Require the fixed completed PRE reference through the New York open, contiguous 10s history from the previous bar, a first confirmed cross and an on-grid stop. The detector's generic level alone cannot authorize entry.
- Halt Resume lacks authoritative tape. Gap Fill and Parabolic Exhaustion are context or risk signals. Opening Fakeout and Failed ORB Fakeout are short signals. None authorizes a long SIM entry.
- The SIM matrix covers 22 canonical long entries and two aliases from synthetic candles through risk approval and refusal. Selection facts and account configuration are controlled. Separate trigger tests isolate each execution owner. They do not establish natural market frequency, profitability or full live execution.

## Staged SIM exits

For an owned trade use request_exit or the frame's exit_requests, keyed by the original trade key. Native-backed SIM sessions require staged exits. The legacy isolated replay helper still models atomic exits. Send protective executions through stop_fill, including during cancellation. Report other executions through fill.

Feed one verified ExitReceipt per trade per frame through exit_receipts. Include the attempt, monotonically increasing reconciliation revision, matching execution ledger and position snapshot, all working sell quantities and replacement state. A CLEAR receipt may release only the net quantity left after pending buys and competing sells are gone. Inspect session.exit_quantities and the SIM cycle trace. These quantities are never transmitted.

After REJECTED or CANCELLED, a later CLEAR revision and explicit membership in retry_keys are both required for the single permitted retry. A second rejection stays frozen for review. A disconnect, timeout, old revision, changed reason, ambiguous fill or missing acknowledgement never authorizes a replacement. Broker-side order identity, automatic crash recovery and real stop replacement remain separate validation work.

## Pending exits across a planned SIM restart

After a decision frame, call `session.account.save_and_disconnect(path)`. Keep its returned digest separately. Use the same cash configuration on a fresh dedicated SIM orchestrator and pass `recovery=dict(path=path, digest=digest, snapshots=snapshots)` to `configure_ross_sim`. The host must supply the latest checkpoint and independent evidence for every outstanding trade. This is an explicit handoff. There is no continuous journal or broker lookup.

- For ordinary positions supply the matching protected Snapshot. For a staged exit supply ExitRecovery(receipt, observed_at, executions) keyed by the original plan key. The receipt contains the complete ledger. The extra mapping contains only newly witnessed execution IDs, each mapped to a pair of order role (ENTRY, STOP or EXIT) and aware execution time.
- Require a newer observation and reconciliation revision, matching attempt, exact prior fills, reconciled quantities and no ambiguous stop replacement. A working sell cannot be resubmitted on restart. A confirmed rejection still consumes its attempt. The original single-retry ceiling survives subsequent restarts.
- A version 3 SIM checkpoint includes Ross attempt counts (including rejected attempts), cooldown ticks and overlay parameters. Restore into a fresh RiskEngine. A changed overlay, malformed counters or an already-used overlay fails restoration. A prior stop request, circuit breaker or kill switch keeps this replay exit-only. Older files without counters cannot enable new entries on the real service.
- Pending exits keep entry processing disabled until reconciled. Settlement cannot open another position on that frame. Re-arm explicitly and supply new evidence. The dedicated orchestrator re-evaluates startup, external positions, recovery authority, daily outcomes and current risk policy at entry. The daily governor reconstructs SIM loss and trade metrics from confirmed terminal outcomes including fees. External broker, storage and provider state remain the host's responsibility.

See [interview lessons](P01_HYPER_SCALPING_LESSONS.md) for proposed discipline metrics and a multi-signal replay.

## Observer archive verification

Run `python -m tools.ross_p01_observer_replay PATH_TO_DAILY_REVIEW.zip` from the repository root in an offline SIM environment. The last line is aggregate JSON. The tool consumes nested V3 and V3.1 windows in memory. It skips interrupted windows and uses the first complete receipt only where one was actually recorded. A bar must have closed by history request time. Historical bars are never forward-filled.

Each quote is tested individually against the strict scanner gates. This cannot reconstruct a complete simultaneous ranking. Independent diagnostic watches use the manual observation path. The replay runs the registry and checks the same ActiveTrading admission guard used before sizing. It cannot arm, fabricate a plan, assign missing authority or dispatch an order.

On the supplied 18 December 2026 review, ten windows completed. Three were excluded for 10197, 1100 and low disk space. Across 2,302 first-complete callbacks, 245 passed quote checks at freeze, 2,045 were stale and 12 failed chronology. The scanner rejected all 245 on unknown float. Another 3,558 snapshot rows lacked first-complete evidence.

Of 258 contract observations with paired history, 108 lacked current completed bars and 112 contained nonpositive volume. The registry evaluated 38, of which four had a current quote. Detections included ABCD (7), Three-Bar Pullback (8), Momentum Reclaim (4), Micro Pullback (1) and Parabolic Exhaustion (3, risk only). Counts are observations and can overlap. All 258 admission checks blocked. Zero natural entries reached sizing or fill management.

For the next observation, capture verified float and issuer catalyst, calibrated volume and prior sessions, and a synchronized completed-bar stream before the quote arrives. Preserve the original trade and callback clocks. Do not loosen the two-second freshness limit.

## Native SIM evidence acquisition

Use a dedicated IBKR scanner provider on its owning thread. After resolving the ranked contracts, pass up to 50 unique (stock, issuer metadata) pairs to session.prepare_native_evidence(candidates, float_provider=floats, scanner_provider=provider). Include symbol, con_id and available issuer identity fields. Run this outside the decision loop before subscribing for time-sensitive quotes. It uses the scanner news service, Yahoo float with Finviz fallback and the existing 35-day history configuration. Returned identities indicate attempted acquisition only. Refresh before the next New York date and create a new session after a connection change.

For each quote batch, call session.acquire_native_rows(provider, quotes, session_label) with ordered (stock, original quote) pairs. Use the returned rows in RossSimFrame.ranked_rows. The scanner owns intraday stats and history. A host with existing enriched scanner rows can supply those directly after preparation. Preserve explicit same-contract halt evidence. An unknown halt status blocks entry. Supply a current decision_at after acquisition. Keep monitoring independent of eligibility through pinned symbols and family_terms.

Inspect session.evidence_blocks per contract after advance. The SIM session revalidates canonical news, checks the strict 20-session denominator and binds current volume to the first complete native request. No stale float fallback, arbitrary headline summary or caller-supplied float can substitute for this preparation. Provider float is symbol-based and the timestamp denotes retrieval, not the issuer's effective date. This path does not retrofit absent fields into V3.1 archives or enable broker orders.
